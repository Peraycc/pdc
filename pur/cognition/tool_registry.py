"""ToolRegistry: декларативный расширяемый реестр инструментов Пур с правами и лимитами.

Реализует:
- `@dataclass ToolSpec`: имя, описание, JSON-схема аргументов, sync/async обработчик,
  разрешение по умолчанию (`permission_default`), флаг подтверждения (`require_confirm`),
  кулдаун (`rate_limit_sec`) и категория (`category`);
- per-instance управление правами и статистикой в SQLite (`tool_permissions`:
  `enabled`, `require_confirm`, `calls_count`, `last_called`, `last_error`, `config`);
- безопасное исполнение `execute` / `call` с проверками `agi.tools`, наличия инструмента,
  разрешения `enabled`, подтверждения `require_confirm`, rate-limit и записью статистики;
- встроенный набор инструментов (`register_builtin_tools`): `calc`, `fact_check`, `research`,
  `ingest_url`, `rss_fetch` (чистый stdlib `xml.etree.ElementTree` RSS/Atom-парсер + SSRF-защита),
  `vault_sync`, `remind` (создаёт напоминание в `prospective_items`);
- компактное описание включённых инструментов для системного промпта (`describe_for_prompt` / `render_prompt`).
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

from ..repeats import norm as norm_text
from .contracts import is_agi_enabled
from .epistemic import EpistemicVigilance
from .ingestion import DocumentIngestor, extract_html_text, fetch_url, validate_url
from .sandbox import SafeSandbox
from .vault import ObsidianVaultSync

log = logging.getLogger("cognition.tools")

_TOOL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_XML_DANGEROUS_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.I)


def _clean_text(text: Any, limit: int = 300) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _xml_local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def parse_rss_xml(xml_text: str | bytes, limit: int = 10) -> dict[str, Any]:
    """Pure-Python парсер RSS 2.0 / Atom 1.0 на stdlib `xml.etree.ElementTree`."""
    if isinstance(xml_text, (bytes, bytearray)):
        try:
            raw = bytes(xml_text).decode("utf-8")
        except UnicodeDecodeError:
            raw = bytes(xml_text).decode("latin-1", errors="replace")
    else:
        raw = str(xml_text or "")

    raw = raw.lstrip("\ufeff").strip()
    if not raw:
        raise ValueError("empty_xml")
    if _XML_DANGEROUS_DECL_RE.search(raw):
        raise ValueError("unsafe_xml_declaration")

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError(f"xml_parse_error:{e}") from None

    cap = max(1, min(50, int(limit)))
    root_tag = _xml_local_tag(root.tag)
    feed_title = ""
    items: list[dict[str, str]] = []

    def _child_text(elem: ET.Element, *names: str) -> str:
        want = set(names)
        for ch in elem:
            if _xml_local_tag(ch.tag) in want and ch.text:
                txt = ch.text.strip()
                if txt:
                    return txt
        return ""

    if root_tag == "feed":
        # Atom 1.0
        feed_title = _clean_text(_child_text(root, "title"), 160)
        for ch in root:
            if _xml_local_tag(ch.tag) != "entry":
                continue
            title = _clean_text(_child_text(ch, "title"), 200)
            link = ""
            for sub in ch:
                if _xml_local_tag(sub.tag) == "link":
                    href = (sub.attrib.get("href") or "").strip()
                    rel = (sub.attrib.get("rel") or "alternate").strip().lower()
                    if href and (not link or rel == "alternate"):
                        link = href
                    elif not link and sub.text and sub.text.strip():
                        link = sub.text.strip()
            raw_sum = _child_text(ch, "summary", "content")
            if "<" in raw_sum and ">" in raw_sum:
                _, raw_sum = extract_html_text(raw_sum)
            summary = _clean_text(raw_sum, 320)
            published = _clean_text(_child_text(ch, "published", "updated"), 64)
            if title or link or summary:
                items.append({
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "published": published,
                })
                if len(items) >= cap:
                    break
    else:
        # RSS 2.0 / RSS 1.0 (RDF)
        channel = None
        for ch in root:
            if _xml_local_tag(ch.tag) == "channel":
                channel = ch
                break
        if channel is not None:
            feed_title = _clean_text(_child_text(channel, "title"), 160)
            item_elems = [c for c in channel if _xml_local_tag(c.tag) == "item"]
        else:
            item_elems = []
        if not item_elems:
            item_elems = [c for c in root if _xml_local_tag(c.tag) == "item"]
        if not feed_title:
            feed_title = _clean_text(_child_text(root, "title"), 160)

        for it in item_elems:
            title = _clean_text(_child_text(it, "title"), 200)
            link = _clean_text(_child_text(it, "link"), 400)
            raw_desc = _child_text(it, "description", "encoded", "summary")
            if "<" in raw_desc and ">" in raw_desc:
                _, raw_desc = extract_html_text(raw_desc)
            summary = _clean_text(raw_desc, 320)
            published = _clean_text(_child_text(it, "pubdate", "date", "published"), 64)
            if title or link or summary:
                items.append({
                    "title": title,
                    "link": link,
                    "summary": summary,
                    "published": published,
                })
                if len(items) >= cap:
                    break

    return {
        "feed_title": feed_title,
        "items": items,
        "count": len(items),
    }


@dataclass
class ToolSpec:
    """Декларативная спецификация инструмента реестра."""

    name: str
    description: str = ""
    schema: dict[str, Any] = field(default_factory=dict)
    handler: Any = None
    permission_default: bool = True
    require_confirm: bool = False
    rate_limit_sec: float = 0.0
    category: str = "core"


class ToolRegistry:
    """Реестр инструментов с per-instance правами, подтверждением, rate-limit и статистикой."""

    def __init__(
        self,
        store: Any,
        clock: Any = None,
        mind: Any = None,
        event_bus: Any = None,
        fetcher: Any = None,
    ):
        self.store = store
        self.clock = clock
        self.mind = mind
        self.event_bus = event_bus
        self.fetcher = fetcher
        self._specs: dict[str, ToolSpec] = {}

    def _now(self, now: float | None = None) -> float:
        if now is not None:
            return float(now)
        if self.clock is not None:
            return float(self.clock.time())
        return float(time.time())

    def _has_table(self, name: str) -> bool:
        return bool(
            self.store.val(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                name,
            )
        )

    def _norm_name(self, name: str) -> str:
        n = str(name or "").strip().lower()
        if not _TOOL_NAME_RE.match(n):
            raise ValueError(f"invalid tool name: {name!r}")
        return n

    def register(
        self,
        name_or_spec: str | ToolSpec,
        handler: Any = None,
        description: str = "",
        schema: dict[str, Any] | None = None,
        require_confirm: bool = False,
        *,
        permission_default: bool = True,
        rate_limit_sec: float = 0.0,
        category: str = "core",
    ) -> None:
        """Зарегистрировать инструмент (принимает `ToolSpec` или аргументы `ToolRegistryProto`)."""
        if isinstance(name_or_spec, ToolSpec):
            spec = ToolSpec(
                name=self._norm_name(name_or_spec.name),
                description=_clean_text(name_or_spec.description, 220),
                schema=dict(name_or_spec.schema or {}),
                handler=name_or_spec.handler,
                permission_default=bool(name_or_spec.permission_default),
                require_confirm=bool(name_or_spec.require_confirm),
                rate_limit_sec=max(0.0, float(name_or_spec.rate_limit_sec or 0.0)),
                category=_clean_text(name_or_spec.category or "core", 32).lower() or "core",
            )
        else:
            spec = ToolSpec(
                name=self._norm_name(name_or_spec),
                description=_clean_text(description, 220),
                schema=dict(schema or {}),
                handler=handler,
                permission_default=bool(permission_default),
                require_confirm=bool(require_confirm),
                rate_limit_sec=max(0.0, float(rate_limit_sec or 0.0)),
                category=_clean_text(category or "core", 32).lower() or "core",
            )

        if not callable(spec.handler):
            raise ValueError(f"tool {spec.name!r} requires a callable handler")
        self._specs[spec.name] = spec

    def unregister(self, name: str) -> bool:
        """Удалить инструмент из реестра."""
        key = str(name or "").strip().lower()
        return self._specs.pop(key, None) is not None

    def _perm_row(self, iid: int, tool_name: str) -> dict[str, Any] | None:
        if not self._has_table("tool_permissions"):
            return None
        return self.store.one(
            "SELECT * FROM tool_permissions WHERE instance_id=? AND tool_name=?",
            iid, tool_name,
        )

    def _merge_spec_and_perm(self, spec: ToolSpec, row: dict[str, Any] | None) -> dict[str, Any]:
        if row is None:
            return {
                "name": spec.name,
                "description": spec.description,
                "schema": dict(spec.schema),
                "category": spec.category,
                "rate_limit_sec": spec.rate_limit_sec,
                "enabled": bool(spec.permission_default),
                "require_confirm": bool(spec.require_confirm),
                "calls_count": 0,
                "last_called": 0.0,
                "last_error": "",
                "config": {},
            }
        return {
            "name": spec.name,
            "description": spec.description,
            "schema": dict(spec.schema),
            "category": spec.category,
            "rate_limit_sec": spec.rate_limit_sec,
            "enabled": bool(int(row.get("enabled") if row.get("enabled") is not None else int(spec.permission_default))),
            "require_confirm": bool(
                int(row.get("require_confirm") if row.get("require_confirm") is not None else int(spec.require_confirm))
            ),
            "calls_count": int(row.get("calls_count") or 0),
            "last_called": float(row.get("last_called") or 0.0),
            "last_error": str(row.get("last_error") or ""),
            "config": _parse_json_dict(row.get("config")),
        }

    def list_tools(self, iid: int | None = None) -> list[dict[str, Any]]:
        """Список зарегистрированных инструментов с per-instance правами и статистикой."""
        perm_map: dict[str, dict[str, Any]] = {}
        if iid is not None and self._has_table("tool_permissions"):
            rows = self.store.all(
                "SELECT * FROM tool_permissions WHERE instance_id=?",
                iid,
            )
            perm_map = {str(r["tool_name"]): dict(r) for r in rows}
        return [
            self._merge_spec_and_perm(spec, perm_map.get(name))
            for name, spec in sorted(self._specs.items())
        ]

    def set_permission(
        self,
        iid: int,
        tool_name: str,
        enabled: bool | None = None,
        require_confirm: bool | None = None,
        config_patch: dict[str, Any] | None = None,
        *,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Обновить права и настройки инструмента для конкретного инстанса."""
        key = str(tool_name or "").strip().lower()
        spec = self._specs.get(key)
        if spec is None:
            return {}

        existing = self._perm_row(iid, key)
        cur_enabled = (
            bool(int(existing["enabled"]))
            if existing is not None and existing.get("enabled") is not None
            else bool(spec.permission_default)
        )
        cur_confirm = (
            bool(int(existing["require_confirm"]))
            if existing is not None and existing.get("require_confirm") is not None
            else bool(spec.require_confirm)
        )
        cur_calls = int(existing.get("calls_count") or 0) if existing is not None else 0
        cur_last = float(existing.get("last_called") or 0.0) if existing is not None else 0.0
        cur_err = str(existing.get("last_error") or "") if existing is not None else ""
        cur_cfg = _parse_json_dict(existing.get("config")) if existing is not None else {}

        new_enabled = cur_enabled if enabled is None else bool(enabled)
        new_confirm = cur_confirm if require_confirm is None else bool(require_confirm)
        patch = config if config is not None else config_patch
        if isinstance(patch, dict):
            cur_cfg.update(patch)

        self.store.run(
            "INSERT OR REPLACE INTO tool_permissions("
            "instance_id, tool_name, enabled, require_confirm, calls_count, last_called, last_error, config"
            ") VALUES(?,?,?,?,?,?,?,?)",
            iid,
            key,
            1 if new_enabled else 0,
            1 if new_confirm else 0,
            cur_calls,
            cur_last,
            cur_err,
            json.dumps(cur_cfg, ensure_ascii=False),
        )
        updated = self._perm_row(iid, key)
        return self._merge_spec_and_perm(spec, updated)

    async def _invoke_handler(
        self,
        handler: Any,
        iid: int,
        args: dict[str, Any],
        mind: Any,
        now: float,
        perm_config: dict[str, Any],
    ) -> Any:
        sig = inspect.signature(handler)
        pos_params = [
            p for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        all_names = set(sig.parameters.keys())

        extra_kw: dict[str, Any] = {}
        if "mind" in all_names or has_var_kw:
            extra_kw["mind"] = mind
        if "now" in all_names or has_var_kw:
            extra_kw["now"] = now
        if "config" in all_names:
            extra_kw["config"] = perm_config

        core_pos = [p for p in pos_params if p.name not in ("mind", "now", "config")]
        if not core_pos and not has_var_pos:
            res = handler(**extra_kw)
        elif len(core_pos) == 1 and not has_var_pos:
            if core_pos[0].name in ("iid", "instance_id"):
                res = handler(iid, **extra_kw)
            else:
                res = handler(args, **extra_kw)
        else:
            res = handler(iid, args, **extra_kw)

        if inspect.isawaitable(res):
            res = await res
        return res

    def _record_call_stats(
        self,
        iid: int,
        spec: ToolSpec,
        existing: dict[str, Any] | None,
        t: float,
        err_msg: str,
    ) -> None:
        enabled = (
            int(existing["enabled"])
            if existing is not None and existing.get("enabled") is not None
            else (1 if spec.permission_default else 0)
        )
        req_conf = (
            int(existing["require_confirm"])
            if existing is not None and existing.get("require_confirm") is not None
            else (1 if spec.require_confirm else 0)
        )
        calls = (int(existing.get("calls_count") or 0) if existing is not None else 0) + 1
        cfg_json = (
            str(existing.get("config") or "{}")
            if existing is not None
            else "{}"
        )
        self.store.run(
            "INSERT OR REPLACE INTO tool_permissions("
            "instance_id, tool_name, enabled, require_confirm, calls_count, last_called, last_error, config"
            ") VALUES(?,?,?,?,?,?,?,?)",
            iid,
            spec.name,
            enabled,
            req_conf,
            calls,
            t,
            err_msg[:300],
            cfg_json,
        )

    async def execute(
        self,
        iid: int,
        tool_name: str,
        args: dict[str, Any] | None = None,
        confirmed: bool = False,
        mind: Any = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Выполнить инструмент с проверкой agi.tools, прав, подтверждения и rate-limit."""
        if not is_agi_enabled(self.store, "agi.tools"):
            return {"ok": False, "result": None, "error": "tools_disabled"}

        key = str(tool_name or "").strip().lower()
        spec = self._specs.get(key)
        if spec is None:
            return {"ok": False, "result": None, "error": f"unknown_tool:{key}"}

        t = self._now(now)
        existing = self._perm_row(iid, key)
        merged = self._merge_spec_and_perm(spec, existing)

        if not merged["enabled"]:
            return {"ok": False, "result": None, "error": f"tool_disabled:{key}"}

        if merged["require_confirm"] and not confirmed:
            return {
                "ok": False,
                "needs_confirm": True,
                "result": None,
                "error": f"confirmation_required:{key}",
            }

        if spec.rate_limit_sec > 0.0 and merged["last_called"] > 0.0:
            elapsed = t - merged["last_called"]
            if 0.0 <= elapsed < spec.rate_limit_sec:
                return {
                    "ok": False,
                    "rate_limited": True,
                    "retry_after": round(spec.rate_limit_sec - elapsed, 2),
                    "result": None,
                    "error": f"rate_limited:{key}",
                }

        resolved_mind = mind if mind is not None else self.mind
        clean_args = dict(args) if isinstance(args, dict) else {}

        try:
            res = await self._invoke_handler(
                spec.handler, iid, clean_args, resolved_mind, t, merged["config"]
            )
        except Exception as e:
            err_txt = f"{type(e).__name__}: {e}"[:300]
            self._record_call_stats(iid, spec, existing, t, err_txt)
            return {"ok": False, "result": None, "error": err_txt}

        if isinstance(res, dict) and res.get("ok") is False:
            err_txt = str(res.get("error") or "tool_failed")[:300]
            self._record_call_stats(iid, spec, existing, t, err_txt)
            return {"ok": False, "result": res, "error": err_txt}

        self._record_call_stats(iid, spec, existing, t, "")

        bus = self.event_bus or (
            getattr(getattr(resolved_mind, "cognition", None), "event_bus", None)
            if resolved_mind is not None
            else None
        )
        if bus is not None and callable(getattr(bus, "emit", None)):
            try:
                bus.emit(
                    iid,
                    "tool_called",
                    {"tool": key, "ok": True},
                    source="tool_registry",
                    now=t,
                )
            except Exception:
                log.debug("не удалось отправить событие tool_called", exc_info=True)

        return {"ok": True, "result": res, "error": ""}

    async def call(
        self,
        iid: int,
        tool_name: str,
        args: dict[str, Any] | None = None,
        confirmed: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Алиас контракта `ToolRegistryProto.call` -> `execute`."""
        return await self.execute(
            iid,
            tool_name,
            args=args,
            confirmed=confirmed,
            mind=self.mind,
            now=now,
        )

    # ------------------------------------------------------------------
    # Встроенные инструменты
    # ------------------------------------------------------------------

    def register_builtin_tools(self, mind: Any = None) -> list[str]:
        """Зарегистрировать стандартные встроенные инструменты Пур."""
        if mind is not None and self.mind is None:
            self.mind = mind

        def _get_mind(m: Any) -> Any:
            return m if m is not None else self.mind

        # 1. calc — безопасная Python AST-песочница
        def _tool_calc(iid: int, args: dict[str, Any], mind: Any = None) -> dict[str, Any]:
            if not is_agi_enabled(self.store, "agi.sandbox"):
                return {"ok": False, "error": "sandbox_disabled", "result": ""}
            code = str(args.get("code") or args.get("expr") or "").strip()
            if not code:
                return {"ok": False, "error": "empty_code", "result": ""}
            m = _get_mind(mind)
            cog = getattr(m, "cognition", None) if m is not None else None
            sb = getattr(cog, "sandbox", None) if cog is not None else None
            if sb is None:
                sb = SafeSandbox()
            return sb.evaluate(code)

        # 2. fact_check — эпистемическая проверка утверждения
        async def _tool_fact_check(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            claim = str(args.get("claim") or "").strip()
            if not claim:
                return {"ok": False, "error": "empty_claim"}
            m = _get_mind(mind)
            cog = getattr(m, "cognition", None) if m is not None else None
            ep = getattr(cog, "epistemic", None) if cog is not None else None
            if ep is None:
                ep = EpistemicVigilance(self.store, self.clock)
            res = await ep.verify_claim(iid, m, claim, now=now)
            return res if res is not None else {"ok": False, "error": "fact_check_unavailable"}

        # 3. research — глубокое многошаговое исследование (или поиск-фоллбек)
        async def _tool_research(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            topic = str(args.get("topic") or args.get("query") or "").strip()
            if not topic:
                return {"ok": False, "error": "empty_topic"}
            m = _get_mind(mind)
            cog = getattr(m, "cognition", None) if m is not None else None
            dr = (
                getattr(cog, "deep_research", None)
                or getattr(cog, "research", None)
                if cog is not None
                else None
            )
            if dr is not None and callable(getattr(dr, "run", None)):
                res = await dr.run(iid, m, topic, now=now)
                return res if isinstance(res, dict) else {"ok": False, "error": "research_empty"}
            search = getattr(m, "search", None) if m is not None else None
            if search is not None and callable(getattr(search, "find", None)):
                found = await search.find(topic)
                return {"ok": bool(found), "topic": topic, "summary": str(found or "")[:1200]}
            return {"ok": False, "error": "research_unavailable"}

        # 4. ingest_url — SSRF-безопасное усвоение веб-страницы/PDF
        async def _tool_ingest_url(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            url = str(args.get("url") or "").strip()
            if not url:
                return {"ok": False, "error": "empty_url"}
            m = _get_mind(mind)
            cog = getattr(m, "cognition", None) if m is not None else None
            ing = getattr(cog, "ingestion", None) if cog is not None else None
            if ing is None:
                ing = DocumentIngestor(self.store, self.clock, fetcher=self.fetcher)
            return await ing.ingest_url(iid, url, now=now, mind=m)

        # 5. rss_fetch — SSRF-безопасное чтение RSS/Atom лент на чистом stdlib ET
        async def _tool_rss_fetch(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            url = str(args.get("url") or "").strip()
            limit = int(args.get("limit") or 5)
            ok_u, reason = validate_url(url, resolve_dns=False)
            if not ok_u:
                return {"ok": False, "error": f"ssrf_blocked:{reason}", "items": []}
            fetcher = self.fetcher or fetch_url
            fetched = await fetcher(url)
            raw_bytes = fetched[0] if isinstance(fetched, tuple) else fetched
            parsed = parse_rss_xml(raw_bytes, limit=limit)
            return {"ok": True, "url": url, **parsed}

        # 6. vault_sync — двусторонняя синхронизация с Obsidian/Markdown
        def _tool_vault_sync(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            m = _get_mind(mind)
            cog = getattr(m, "cognition", None) if m is not None else None
            vault = getattr(cog, "vault", None) if cog is not None else None
            if vault is None:
                vault = ObsidianVaultSync(self.store, self.clock)
            vdir = args.get("vault_dir")
            return vault.sync(iid, vault_dir=vdir, now=now)

        # 7. remind — создать напоминание в prospective_items
        def _tool_remind(
            iid: int, args: dict[str, Any], mind: Any = None, now: float | None = None
        ) -> dict[str, Any]:
            title = _clean_text(args.get("title") or args.get("text") or "", 180)
            if not title:
                return {"ok": False, "error": "empty_title"}
            t = self._now(now)
            due_ts = args.get("due_ts")
            if due_ts is not None and not isinstance(due_ts, bool):
                next_due = float(due_ts)
            elif args.get("in_hours") is not None:
                next_due = t + max(0.0, float(args["in_hours"])) * 3600.0
            else:
                mins = float(args.get("in_minutes") or 60.0)
                next_due = t + max(0.0, mins) * 60.0

            user_id = args.get("user_id")
            if user_id is not None and not isinstance(user_id, bool):
                try:
                    uid = int(user_id)
                    exists = self.store.val("SELECT id FROM users WHERE id=?", uid)
                    user_id = uid if exists else None
                except (TypeError, ValueError):
                    user_id = None
            else:
                user_id = None

            nt = norm_text(title) or title.lower()
            sched = json.dumps({"kind": "once", "due": round(next_due, 2)}, ensure_ascii=False)
            self.store.run(
                "INSERT INTO prospective_items("
                "instance_id, user_id, kind, title, norm_title, schedule, confidence, "
                "last_triggered, next_due, status, source, created, updated"
                ") VALUES(?,?,?,?,?,?,0.9,0.0,?,'active','tool',?,?) "
                "ON CONFLICT(instance_id, kind, norm_title) DO UPDATE SET "
                "title=excluded.title, user_id=excluded.user_id, schedule=excluded.schedule, "
                "next_due=excluded.next_due, status='active', updated=excluded.updated",
                iid, user_id, "reminder", title, nt[:160], sched, next_due, t, t,
            )
            row = self.store.one(
                "SELECT id, title, next_due, status FROM prospective_items "
                "WHERE instance_id=? AND kind='reminder' AND norm_title=?",
                iid, nt[:160],
            )
            return {
                "ok": True,
                "id": int(row["id"]) if row else 0,
                "title": title,
                "next_due": next_due,
            }

        specs = [
            ToolSpec(
                name="calc",
                description="Точный расчёт формул и статистики в безопасной Python-песочнице",
                schema={"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
                handler=_tool_calc,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=0.0,
                category="math",
            ),
            ToolSpec(
                name="fact_check",
                description="Проверить спорное утверждение на противоречия и достоверность",
                schema={"type": "object", "properties": {"claim": {"type": "string"}}, "required": ["claim"]},
                handler=_tool_fact_check,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=2.0,
                category="epistemic",
            ),
            ToolSpec(
                name="research",
                description="Провести многошаговое исследование сложной темы",
                schema={"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]},
                handler=_tool_research,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=30.0,
                category="knowledge",
            ),
            ToolSpec(
                name="ingest_url",
                description="Изучить статью или PDF по публичной ссылке и сохранить знания в память",
                schema={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
                handler=_tool_ingest_url,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=5.0,
                category="knowledge",
            ),
            ToolSpec(
                name="rss_fetch",
                description="Прочитать свежие записи из публичной RSS/Atom ленты",
                schema={
                    "type": "object",
                    "properties": {"url": {"type": "string"}, "limit": {"type": "integer"}},
                    "required": ["url"],
                },
                handler=_tool_rss_fetch,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=10.0,
                category="web",
            ),
            ToolSpec(
                name="vault_sync",
                description="Синхронизировать знания с локальным Markdown/Obsidian-хранилищем",
                schema={"type": "object", "properties": {"vault_dir": {"type": "string"}}},
                handler=_tool_vault_sync,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=5.0,
                category="memory",
            ),
            ToolSpec(
                name="remind",
                description="Поставить напоминание в проспективную память",
                schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "in_minutes": {"type": "number"},
                        "in_hours": {"type": "number"},
                        "due_ts": {"type": "number"},
                    },
                    "required": ["title"],
                },
                handler=_tool_remind,
                permission_default=True,
                require_confirm=False,
                rate_limit_sec=0.0,
                category="memory",
            ),
        ]
        for sp in specs:
            self.register(sp)
        return [sp.name for sp in specs]

    def describe_for_prompt(self, iid: int, max_chars: int = 350) -> str:
        """Компактный список включённых инструментов для системного промпта."""
        budget = max(0, int(max_chars))
        if budget < 40 or not is_agi_enabled(self.store, "agi.tools"):
            return ""

        enabled_tools = [t for t in self.list_tools(iid) if t["enabled"]]
        if not enabled_tools:
            return ""

        header = "ДОСТУПНЫЕ ИНСТРУМЕНТЫ:"
        lines = [header]
        used = len(header)
        for t in enabled_tools:
            tag = " [подтв.]" if t["require_confirm"] else ""
            desc = t["description"][:64]
            line = f"- {t['name']}{tag}: {desc}" if desc else f"- {t['name']}{tag}"
            add = 1 + len(line)
            if used + add <= budget:
                lines.append(line)
                used += add
            else:
                avail = budget - used - 1
                if avail >= 20 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip(" ,;:") + "…")
                break

        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: max(1, budget - 1)].rstrip(" ,;:") + "…"
        return text

    def render_prompt(self, iid: int, max_chars: int = 320) -> str:
        """Алиас контракта `ToolRegistryProto.render_prompt` -> `describe_for_prompt`."""
        return self.describe_for_prompt(iid, max_chars=max_chars)
