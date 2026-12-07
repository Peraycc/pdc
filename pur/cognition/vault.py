"""ObsidianVaultSync: двусторонняя синхронизация памяти Пур с Obsidian/Markdown-хранилищем.

Реализует безопасный экспорт и обратный импорт без внешних зависимостей:
- защита от path traversal (`..`, выход симлинков или относительных путей за пределы корня);
- экспорт в чистый UTF-8 Markdown с YAML frontmatter (`--- ... ---`):
  - `concepts/<slug>.md` — понятия SM-2 с реальными Obsidian-ссылками `[[Concept Name]]`
    из `concept_links`, процентом владения, интервалом SM-2, `## Понимание` и чеклистом `## Пробелы`;
  - `chapters/<id>-<slug>.md` — автобиографические главы (`life_chapters`);
  - `projects/<id>-<slug>.md` — творческие мини-проекты (`creative_projects` с шагами и артефактом);
  - `beliefs/beliefs.md` — активные убеждения, сгруппированные по доменам с уверенностью;
  - `diary/<day>.md` — дневниковые записи (`day` + `episode`);
- отслеживание `content_hash` в `vault_sync_state`: неизменённые файлы пропускаются, а ручные
  правки пользователя на диске не затираются при `overwrite=False`;
- двусторонняя синхронизация `sync()`: сначала `import_vault` (переносит ручные правки
  пользователя из `concepts/*.md` и `projects/*.md` обратно в SQLite), затем `export_vault`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .. import config
from ..repeats import norm as norm_text
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.vault")

MAX_SUMMARY_CHARS = 800
MAX_ARTIFACT_CHARS = 4000
MAX_GAPS = 8

_SLUG_BAD_RE = re.compile(r"[^a-zа-яё0-9_-]+", re.I)
_WIN_RESERVED = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
_CHECKLIST_RE = re.compile(r"^\s*-\s*\[([ xX])\]\s*(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*-\s+(.+?)\s*$")
_DAY_SAFE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

_SUMMARY_PLACEHOLDER = "(пока без описания)"
_GAPS_PLACEHOLDER = "_нет открытых пробелов_"


def _content_hash(text: str) -> str:
    norm = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _slugify(text: Any, fallback: str = "item") -> str:
    raw = str(text or "").strip().lower()
    raw = re.sub(r"\s+", "-", raw)
    slug = _SLUG_BAD_RE.sub("-", raw)
    slug = re.sub(r"-{2,}", "-", slug).strip("-._")[:60]
    if not slug or slug in _WIN_RESERVED:
        slug = fallback
    return slug


def _yaml_quote(val: Any) -> str:
    s = str(val if val is not None else "").replace("\r\n", " ").replace("\n", " ").strip()
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _render_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k}: {v}")
        elif isinstance(v, list):
            lines.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
        else:
            lines.append(f"{k}: {_yaml_quote(v)}")
    lines.append("---")
    return "\n".join(lines)


def _parse_yaml_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "None", "~"):
        return None
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        inner = s[1:-1]
        if s.startswith('"'):
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    if s.startswith("[") and s.endswith("]"):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            pass
    try:
        if "." in s or "e" in s.lower():
            return float(s)
        return int(s)
    except ValueError:
        return s


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Pure-Python разбор YAML frontmatter `--- ... ---` -> `(meta, body)`."""
    norm = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not norm.startswith("---\n"):
        return {}, norm
    lines = norm.split("\n")
    end_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return {}, norm

    meta: dict[str, Any] = {}
    cur_list_key: str | None = None
    for ln in lines[1:end_idx]:
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        if cur_list_key is not None and ln.lstrip().startswith("- "):
            item = _parse_yaml_scalar(ln.lstrip()[2:])
            meta[cur_list_key].append(item)
            continue
        cur_list_key = None
        if ":" not in ln:
            continue
        key, val_raw = ln.split(":", 1)
        k = key.strip()
        if not k:
            continue
        if not val_raw.strip():
            meta[k] = []
            cur_list_key = k
        else:
            meta[k] = _parse_yaml_scalar(val_raw)

    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return meta, body


def _extract_sections(body: str) -> tuple[str, dict[str, str]]:
    """Разбить Markdown-тело на заголовок `# ...` и словарь секций `## Heading -> content`."""
    title = ""
    sections: dict[str, list[str]] = {}
    cur_sec: str | None = None
    for ln in body.replace("\r\n", "\n").split("\n"):
        stripped = ln.strip()
        if not title and stripped.startswith("# ") and not stripped.startswith("## "):
            title = stripped[2:].strip()
            continue
        if stripped.startswith("## "):
            cur_sec = stripped[3:].strip().lower()
            sections.setdefault(cur_sec, [])
            continue
        if cur_sec is not None:
            sections[cur_sec].append(ln)
        else:
            sections.setdefault("_preamble", []).append(ln)
    return title, {k: "\n".join(v).strip() for k, v in sections.items()}


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def _norm_key(name: str) -> str:
    n = norm_text(name or "")
    if n:
        return n[:120]
    return " ".join(str(name or "").strip().lower().replace("ё", "е").split())[:120]


class ObsidianVaultSync:
    """Двусторонняя синхронизация знаний Пур с локальным Obsidian/Markdown-хранилищем."""

    def __init__(
        self,
        store: Any,
        clock: Any = None,
        vault_dir: str | Path | None = None,
    ):
        self.store = store
        self.clock = clock
        self.vault_dir = vault_dir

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

    def _resolve_vault_root(self, vault_dir: str | Path | None = None) -> Path:
        """Безопасно разрешить директорию хранилища с жёсткой блокировкой path traversal (`..`)."""
        raw = vault_dir if vault_dir is not None else (
            self.vault_dir if self.vault_dir is not None else getattr(config, "AGI_VAULT_DIR", "data/vault")
        )
        raw_str = str(raw or "").strip()
        if not raw_str or "\x00" in raw_str:
            raise ValueError("invalid vault_dir")

        p = Path(raw_str)
        if ".." in p.parts:
            raise ValueError(f"path traversal ('..') is forbidden in vault_dir: {raw_str!r}")

        if p.is_absolute():
            return p.resolve()

        # Относительный путь привязывается к базовому корню (self.vault_dir если он абсолютный, иначе config.ROOT).
        if vault_dir is not None and self.vault_dir is not None:
            base_raw = Path(str(self.vault_dir))
            if ".." in base_raw.parts:
                raise ValueError("path traversal ('..') is forbidden in base vault_dir")
            base = base_raw.resolve() if base_raw.is_absolute() else (config.ROOT / base_raw).resolve()
        else:
            base = config.ROOT.resolve()

        resolved = (base / p).resolve()
        if not resolved.is_relative_to(base):
            raise ValueError(f"vault_dir escapes base root: {raw_str!r}")
        return resolved

    def _safe_vault_file(self, root: Path, rel_path: str | Path) -> Path:
        """Проверить, что целевой файл (включая симлинки) строго внутри `root`."""
        rel_str = str(rel_path or "").replace("\\", "/").strip()
        if not rel_str or "\x00" in rel_str:
            raise ValueError("empty or invalid rel_path")
        rp = Path(rel_str)
        if rp.is_absolute() or ".." in rp.parts:
            raise ValueError(f"path traversal forbidden in rel_path: {rel_str!r}")
        root_resolved = root.resolve()
        full = (root_resolved / rp).resolve()
        if not full.is_relative_to(root_resolved):
            raise ValueError(f"file escapes vault root: {rel_str!r}")
        return full

    def _unpack_dir_and_now(
        self,
        vault_dir: str | Path | float | None,
        now: float | None,
    ) -> tuple[str | Path | None, float]:
        # Совместимость с VaultSyncProto(iid, now) и брифом (iid, vault_dir, now).
        if isinstance(vault_dir, (int, float)) and not isinstance(vault_dir, bool) and now is None:
            return None, self._now(float(vault_dir))
        return vault_dir, self._now(now)

    # ------------------------------------------------------------------
    # Рендеринг Markdown-файлов
    # ------------------------------------------------------------------

    def _build_export_items(self, iid: int) -> list[tuple[str, str, int | None, str, float]]:
        """Сформировать список `(rel_path, entity_type, entity_id, content, entity_updated)` для инстанса."""
        items: list[tuple[str, str, int | None, str, float]] = []

        # 1. Понятия (concepts/<slug>.md) с [[wikilinks]] из concept_links.
        if self._has_table("concepts"):
            c_rows = self.store.all(
                "SELECT * FROM concepts WHERE instance_id=? ORDER BY id ASC",
                iid,
            )
            by_id: dict[int, dict[str, Any]] = {int(r["id"]): dict(r) for r in c_rows}
            links_by_cid: dict[int, list[tuple[str, str, str]]] = defaultdict(list)
            link_ts_by_cid: dict[int, float] = defaultdict(float)
            if self._has_table("concept_links"):
                l_rows = self.store.all(
                    "SELECT src_id, dst_id, relation, note, created FROM concept_links "
                    "WHERE instance_id=? ORDER BY strength DESC, id ASC",
                    iid,
                )
                for lr in l_rows:
                    sid, did = int(lr["src_id"]), int(lr["dst_id"])
                    rel = str(lr.get("relation") or "related")
                    note = str(lr.get("note") or "").strip()
                    l_ts = float(lr.get("created") or 0.0)
                    if sid in by_id and did in by_id:
                        links_by_cid[sid].append((rel, str(by_id[did]["name"]), note))
                        links_by_cid[did].append((f"{rel} (обратн.)", str(by_id[sid]["name"]), note))
                        link_ts_by_cid[sid] = max(link_ts_by_cid[sid], l_ts)
                        link_ts_by_cid[did] = max(link_ts_by_cid[did], l_ts)

            used_slugs: set[str] = set()
            for r in c_rows:
                cid = int(r["id"])
                name = str(r["name"])
                base_slug = _slugify(name, fallback=f"concept-{cid}")
                slug = base_slug if base_slug not in used_slugs else f"{base_slug}-{cid}"
                used_slugs.add(slug)

                mastery = float(r.get("mastery") or 0.2)
                mastery_pct = int(round(mastery * 100))
                interval_h = round(float(r.get("interval_h") or 24.0), 2)
                reps = int(r.get("reps") or 0)
                domain = str(r.get("domain") or "general")
                summary = str(r.get("summary") or "").strip()
                gaps = [str(g).strip() for g in _parse_json_list(r.get("gaps")) if str(g).strip()]
                ent_ts = max(float(r.get("updated") or r.get("created") or 0.0), link_ts_by_cid.get(cid, 0.0))

                fm = _render_frontmatter({
                    "id": cid,
                    "instance_id": int(iid),
                    "type": "concept",
                    "name": name,
                    "domain": domain,
                    "mastery": round(mastery, 4),
                    "mastery_pct": mastery_pct,
                    "interval_h": interval_h,
                    "reps": reps,
                })
                lines = [
                    fm,
                    f"# {name}",
                    "",
                    f"- Домен: `{domain}`",
                    f"- Владение: {mastery_pct}% (интервал SM-2: {interval_h} ч, повторений: {reps})",
                    "",
                    "## Понимание",
                    summary or _SUMMARY_PLACEHOLDER,
                    "",
                    "## Пробелы",
                ]
                if gaps:
                    for g in gaps:
                        lines.append(f"- [ ] {g}")
                else:
                    lines.append(_GAPS_PLACEHOLDER)

                c_links = links_by_cid.get(cid) or []
                if c_links:
                    lines.append("")
                    lines.append("## Связи")
                    seen_l: set[tuple[str, str]] = set()
                    for rel, other_name, note in c_links:
                        lk = (rel, other_name)
                        if lk in seen_l:
                            continue
                        seen_l.add(lk)
                        suffix = f" — {note}" if note else ""
                        lines.append(f"- {rel}: [[{other_name}]]{suffix}")

                content = "\n".join(lines).rstrip() + "\n"
                items.append((f"concepts/{slug}.md", "concept", cid, content, ent_ts))

        # 2. Автобиографические главы (chapters/<id>-<slug>.md).
        if self._has_table("life_chapters"):
            ch_rows = self.store.all(
                "SELECT * FROM life_chapters WHERE instance_id=? ORDER BY id ASC",
                iid,
            )
            for ch in ch_rows:
                chid = int(ch["id"])
                title = str(ch["title"])
                slug = _slugify(title, fallback="chapter")
                themes = [str(x).strip() for x in _parse_json_list(ch.get("themes")) if str(x).strip()]
                mood_avg = round(float(ch.get("mood_avg") or 0.0), 3)
                ent_ts = float(ch.get("created") or ch.get("period_end") or 0.0)
                fm = _render_frontmatter({
                    "id": chid,
                    "instance_id": int(iid),
                    "type": "chapter",
                    "title": title,
                    "mood_avg": mood_avg,
                })
                lines = [fm, f"# {title}", "", str(ch.get("summary") or "").strip()]
                if themes:
                    lines.extend(["", "## Темы", *(f"- {th}" for th in themes)])
                growth = str(ch.get("growth_notes") or "").strip()
                if growth:
                    lines.extend(["", "## Рост и наблюдения", growth])
                content = "\n".join(lines).rstrip() + "\n"
                items.append((f"chapters/{chid}-{slug}.md", "chapter", chid, content, ent_ts))

        # 3. Творческие мини-проекты (projects/<id>-<slug>.md).
        if self._has_table("creative_projects"):
            pr_rows = self.store.all(
                "SELECT * FROM creative_projects WHERE instance_id=? ORDER BY id ASC",
                iid,
            )
            for pr in pr_rows:
                pid = int(pr["id"])
                title = str(pr["title"])
                slug = _slugify(title, fallback="project")
                kind = str(pr.get("kind") or "note")
                status = str(pr.get("status") or "active")
                steps = _parse_json_list(pr.get("steps"))
                artifact = str(pr.get("artifact") or "").strip()
                ent_ts = float(pr.get("updated") or pr.get("created") or 0.0)

                fm = _render_frontmatter({
                    "id": pid,
                    "instance_id": int(iid),
                    "type": "project",
                    "title": title,
                    "kind": kind,
                    "status": status,
                })
                lines = [
                    fm,
                    f"# {title}",
                    "",
                    f"- Вид: `{kind}`",
                    f"- Статус: `{status}`",
                    "",
                    "## Шаги",
                ]
                if steps:
                    for st in steps:
                        if isinstance(st, dict):
                            mark = "x" if st.get("done") else " "
                            txt = str(st.get("text") or "").strip()
                        else:
                            mark = " "
                            txt = str(st).strip()
                        if txt:
                            lines.append(f"- [{mark}] {txt}")
                else:
                    lines.append("_шаги не заданы_")

                lines.extend(["", "## Артефакт", artifact or ""])
                content = "\n".join(lines).rstrip() + "\n"
                items.append((f"projects/{pid}-{slug}.md", "project", pid, content, ent_ts))

        # 4. Убеждения (beliefs/beliefs.md), сгруппированные по домену с уверенностью.
        if self._has_table("beliefs"):
            b_rows = self.store.all(
                "SELECT domain, rule, confidence, updated, created FROM beliefs "
                "WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
                "ORDER BY domain ASC, confidence DESC, id DESC",
                iid,
            )
            if b_rows:
                by_dom: dict[str, list[dict[str, Any]]] = defaultdict(list)
                ent_ts = 0.0
                for b in b_rows:
                    by_dom[str(b.get("domain") or "general")].append(b)
                    ent_ts = max(ent_ts, float(b.get("updated") or b.get("created") or 0.0))
                fm = _render_frontmatter({
                    "instance_id": int(iid),
                    "type": "beliefs",
                    "count": len(b_rows),
                })
                lines = [fm, "# Убеждения и уроки"]
                for dom in sorted(by_dom):
                    lines.extend(["", f"## {dom}"])
                    for b in by_dom[dom]:
                        pct = int(round(float(b.get("confidence") or 0.6) * 100))
                        lines.append(f"- ({pct}%) {str(b['rule']).strip()}")
                content = "\n".join(lines).rstrip() + "\n"
                items.append(("beliefs/beliefs.md", "beliefs", None, content, ent_ts))

        # 5. Дневник (diary/<day>.md) для kind IN ('day', 'episode').
        if self._has_table("diary"):
            d_rows = self.store.all(
                "SELECT id, kind, day, text, ts FROM diary "
                "WHERE instance_id=? AND kind IN ('day', 'episode') "
                "ORDER BY day ASC, ts ASC, id ASC",
                iid,
            )
            by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for d in d_rows:
                raw_day = str(d.get("day") or "").strip()
                if not _DAY_SAFE_RE.match(raw_day):
                    ts_v = float(d.get("ts") or 0.0)
                    raw_day = time.strftime("%Y-%m-%d", time.gmtime(ts_v)) if ts_v > 0 else f"entry-{d['id']}"
                by_day[raw_day].append(d)

            for day_key in sorted(by_day):
                entries = by_day[day_key]
                ent_ts = max((float(e.get("ts") or 0.0) for e in entries), default=0.0)
                fm = _render_frontmatter({
                    "instance_id": int(iid),
                    "type": "diary",
                    "day": day_key,
                })
                lines = [fm, f"# Дневник — {day_key}"]
                for ent in entries:
                    heading = "Эпизодический итог" if ent["kind"] == "episode" else "Запись дня"
                    txt = str(ent.get("text") or "").strip()
                    if txt:
                        lines.extend(["", f"## {heading}", txt])
                content = "\n".join(lines).rstrip() + "\n"
                items.append((f"diary/{day_key}.md", "diary", None, content, ent_ts))

        return items

    # ------------------------------------------------------------------
    # Экспорт / Импорт / Синхронизация / Статус
    # ------------------------------------------------------------------

    def export_vault(
        self,
        iid: int,
        vault_dir: str | Path | float | None = None,
        now: float | None = None,
        *,
        overwrite: bool = False,
        _skip_paths: set[str] | None = None,
    ) -> dict[str, Any]:
        """Экспортировать знания инстанса в Markdown-файлы, не затирая ручные правки на диске."""
        resolved_dir, t = self._unpack_dir_and_now(vault_dir, now)
        root = self._resolve_vault_root(resolved_dir)
        if not is_agi_enabled(self.store, "agi.vault"):
            return {"ok": False, "disabled": True, "exported": 0, "skipped": 0, "preserved": 0, "dir": str(root)}

        root.mkdir(parents=True, exist_ok=True)
        items = self._build_export_items(iid)

        state_rows = self.store.all(
            "SELECT rel_path, content_hash, synced_ts FROM vault_sync_state WHERE instance_id=?",
            iid,
        )
        state_map: dict[str, tuple[str, float]] = {
            str(r["rel_path"]): (str(r.get("content_hash") or ""), float(r.get("synced_ts") or 0.0))
            for r in state_rows
        }

        exported = 0
        skipped = 0
        preserved = 0
        skip_set = _skip_paths or set()

        for rel_path, entity_type, entity_id, content, ent_ts in items:
            if rel_path in skip_set:
                skipped += 1
                continue
            full = self._safe_vault_file(root, rel_path)
            new_hash = _content_hash(content)
            stored_hash, synced_ts = state_map.get(rel_path, ("", 0.0))

            if full.exists():
                try:
                    disk_text = full.read_text(encoding="utf-8")
                    disk_hash = _content_hash(disk_text)
                except OSError:
                    disk_hash = ""
                if disk_hash == new_hash:
                    if stored_hash != new_hash:
                        self.store.run(
                            "INSERT OR REPLACE INTO vault_sync_state("
                            "instance_id, rel_path, entity_type, entity_id, content_hash, synced_ts"
                            ") VALUES(?,?,?,?,?,?)",
                            iid, rel_path, entity_type, entity_id, new_hash, t,
                        )
                    skipped += 1
                    continue
                if stored_hash and disk_hash == stored_hash and ent_ts > 0.0 and ent_ts <= synced_ts and not overwrite:
                    # Ни диск, ни запись в БД не менялись со времени последней синхронизации (включая импорт правок).
                    skipped += 1
                    continue
                if stored_hash and disk_hash and disk_hash != stored_hash and not overwrite:
                    # Файл изменён пользователем вручную — не затираем его вслепую!
                    skipped += 1
                    preserved += 1
                    continue

            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8", newline="\n")
            self.store.run(
                "INSERT OR REPLACE INTO vault_sync_state("
                "instance_id, rel_path, entity_type, entity_id, content_hash, synced_ts"
                ") VALUES(?,?,?,?,?,?)",
                iid, rel_path, entity_type, entity_id, new_hash, t,
            )
            exported += 1

        return {
            "ok": True,
            "exported": exported,
            "skipped": skipped,
            "preserved": preserved,
            "dir": str(root),
        }

    def _import_concept_file(
        self,
        iid: int,
        rel_path: str,
        meta: dict[str, Any],
        body: str,
        state: dict[str, Any] | None,
        disk_hash: str,
        t: float,
    ) -> bool:
        if not self._has_table("concepts"):
            return False

        title, sections = _extract_sections(body)
        raw_summary = sections.get("понимание")
        if raw_summary is None:
            # Фоллбек: берём содержательные строки преамбулы, кроме служебных буллетов.
            pre_lines = [
                ln.strip()
                for ln in sections.get("_preamble", "").splitlines()
                if ln.strip() and not ln.strip().startswith(("- Домен:", "- Владение:"))
            ]
            raw_summary = "\n".join(pre_lines)
        summary = raw_summary.strip()
        if summary == _SUMMARY_PLACEHOLDER:
            summary = ""
        summary = summary[:MAX_SUMMARY_CHARS]

        has_gaps_sec = "пробелы" in sections
        parsed_gaps: list[str] = []
        if has_gaps_sec:
            for ln in sections["пробелы"].splitlines():
                s = ln.strip()
                if not s or s == _GAPS_PLACEHOLDER:
                    continue
                m_chk = _CHECKLIST_RE.match(s)
                if m_chk:
                    if m_chk.group(1).lower() != "x":
                        g = m_chk.group(2).strip()[:180]
                        if g and g not in parsed_gaps:
                            parsed_gaps.append(g)
                    continue
                m_bul = _BULLET_RE.match(s)
                if m_bul:
                    g = m_bul.group(1).strip()[:180]
                    if g and g not in parsed_gaps:
                        parsed_gaps.append(g)
                if len(parsed_gaps) >= MAX_GAPS:
                    break

        # Ищем целевую запись понятия для ЭТОГО instance_id.
        target = None
        cand_id = (state.get("entity_id") if state else None) or meta.get("id")
        if cand_id is not None and not isinstance(cand_id, bool):
            try:
                target = self.store.one(
                    "SELECT * FROM concepts WHERE id=? AND instance_id=?",
                    int(cand_id), iid,
                )
            except (TypeError, ValueError):
                target = None

        concept_name = str(meta.get("name") or title or "").strip()[:120]
        if target is None and concept_name:
            nn = _norm_key(concept_name)
            if nn:
                target = self.store.one(
                    "SELECT * FROM concepts WHERE instance_id=? AND norm_name=?",
                    iid, nn,
                )

        if target is not None:
            cid = int(target["id"])
            final_gaps_json = (
                json.dumps(parsed_gaps[:MAX_GAPS], ensure_ascii=False)
                if has_gaps_sec
                else str(target.get("gaps") or "[]")
            )
            self.store.run(
                "UPDATE concepts SET summary=?, gaps=?, updated=? WHERE id=? AND instance_id=?",
                summary, final_gaps_json, t, cid, iid,
            )
            self.store.run(
                "INSERT OR REPLACE INTO vault_sync_state("
                "instance_id, rel_path, entity_type, entity_id, content_hash, synced_ts"
                ") VALUES(?,?,?,?,?,?)",
                iid, rel_path, "concept", cid, disk_hash, t,
            )
            return True

        # Если пользователь создал новую заметку понятия прямо в Obsidian — импортируем её.
        if concept_name:
            nn = _norm_key(concept_name)
            if nn:
                dom = re.sub(r"[^a-z0-9_-]", "", str(meta.get("domain") or "general").strip().lower())[:32] or "general"
                cid = self.store.run(
                    "INSERT INTO concepts("
                    "instance_id, name, norm_name, domain, summary, gaps, mastery, ease, interval_h, "
                    "reps, lapses, next_review, source, created, updated, last_studied"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    iid, concept_name, nn, dom, summary,
                    json.dumps(parsed_gaps[:MAX_GAPS], ensure_ascii=False),
                    0.25 if summary else 0.20, 2.5, 24.0, 0, 0, t + 24.0 * 3600.0, "vault", t, t, 0.0,
                )
                self.store.run(
                    "INSERT OR REPLACE INTO vault_sync_state("
                    "instance_id, rel_path, entity_type, entity_id, content_hash, synced_ts"
                    ") VALUES(?,?,?,?,?,?)",
                    iid, rel_path, "concept", int(cid), disk_hash, t,
                )
                return True
        return False

    def _import_project_file(
        self,
        iid: int,
        rel_path: str,
        meta: dict[str, Any],
        body: str,
        state: dict[str, Any] | None,
        disk_hash: str,
        t: float,
    ) -> bool:
        if not self._has_table("creative_projects"):
            return False

        cand_id = (state.get("entity_id") if state else None) or meta.get("id")
        if cand_id is None or isinstance(cand_id, bool):
            return False
        try:
            pid = int(cand_id)
        except (TypeError, ValueError):
            return False

        target = self.store.one(
            "SELECT * FROM creative_projects WHERE id=? AND instance_id=?",
            pid, iid,
        )
        if target is None:
            return False

        _, sections = _extract_sections(body)
        has_artifact = "артефакт" in sections
        new_artifact = sections["артефакт"].strip()[:MAX_ARTIFACT_CHARS] if has_artifact else str(target.get("artifact") or "")

        new_steps_json = str(target.get("steps") or "[]")
        if "шаги" in sections:
            parsed_steps: list[dict[str, Any]] = []
            for ln in sections["шаги"].splitlines():
                m_chk = _CHECKLIST_RE.match(ln.strip())
                if m_chk:
                    parsed_steps.append({
                        "text": m_chk.group(2).strip()[:160],
                        "done": m_chk.group(1).lower() == "x",
                    })
            if parsed_steps:
                new_steps_json = json.dumps(parsed_steps[:12], ensure_ascii=False)

        self.store.run(
            "UPDATE creative_projects SET artifact=?, steps=?, updated=? WHERE id=? AND instance_id=?",
            new_artifact, new_steps_json, t, pid, iid,
        )
        self.store.run(
            "INSERT OR REPLACE INTO vault_sync_state("
            "instance_id, rel_path, entity_type, entity_id, content_hash, synced_ts"
            ") VALUES(?,?,?,?,?,?)",
            iid, rel_path, "project", pid, disk_hash, t,
        )
        return True

    def import_vault(
        self,
        iid: int,
        vault_dir: str | Path | float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Импортировать ручные правки из `concepts/*.md` и `projects/*.md` обратно в SQLite."""
        resolved_dir, t = self._unpack_dir_and_now(vault_dir, now)
        root = self._resolve_vault_root(resolved_dir)
        if not is_agi_enabled(self.store, "agi.vault"):
            return {"ok": False, "disabled": True, "imported": 0, "skipped": 0, "dir": str(root), "paths": []}
        if not root.exists():
            return {"ok": True, "imported": 0, "skipped": 0, "dir": str(root), "paths": []}

        state_rows = self.store.all(
            "SELECT * FROM vault_sync_state WHERE instance_id=?",
            iid,
        )
        state_map: dict[str, dict[str, Any]] = {str(r["rel_path"]): dict(r) for r in state_rows}

        imported = 0
        skipped = 0
        imported_paths: list[str] = []

        for folder, kind in (("concepts", "concept"), ("projects", "project")):
            sub = root / folder
            if not sub.is_dir():
                continue
            for md_file in sorted(sub.glob("*.md")):
                rel_path = f"{folder}/{md_file.name}"
                try:
                    safe_path = self._safe_vault_file(root, rel_path)
                    disk_text = safe_path.read_text(encoding="utf-8")
                except (ValueError, OSError):
                    skipped += 1
                    continue

                disk_hash = _content_hash(disk_text)
                state = state_map.get(rel_path)
                if state is not None and disk_hash == str(state.get("content_hash") or ""):
                    skipped += 1
                    continue

                meta, body = parse_frontmatter(disk_text)
                # Строгая изоляция по instance_id: чужие файлы не импортируем.
                meta_iid = meta.get("instance_id")
                if meta_iid is not None and not isinstance(meta_iid, bool):
                    try:
                        if int(meta_iid) != int(iid):
                            skipped += 1
                            continue
                    except (TypeError, ValueError):
                        pass

                ok_imp = (
                    self._import_concept_file(iid, rel_path, meta, body, state, disk_hash, t)
                    if kind == "concept"
                    else self._import_project_file(iid, rel_path, meta, body, state, disk_hash, t)
                )
                if ok_imp:
                    imported += 1
                    imported_paths.append(rel_path)
                else:
                    skipped += 1

        return {
            "ok": True,
            "imported": imported,
            "skipped": skipped,
            "dir": str(root),
            "paths": imported_paths,
        }

    def sync(
        self,
        iid: int,
        vault_dir: str | Path | float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Двусторонняя синхронизация: сначала import_vault (уважает правки на диске), затем export_vault."""
        resolved_dir, t = self._unpack_dir_and_now(vault_dir, now)
        root = self._resolve_vault_root(resolved_dir)
        if not is_agi_enabled(self.store, "agi.vault"):
            return {
                "ok": False,
                "disabled": True,
                "imported": 0,
                "exported": 0,
                "skipped": 0,
                "dir": str(root),
            }

        imp = self.import_vault(iid, resolved_dir, now=t)
        just_imported = set(imp.get("paths") or [])
        exp = self.export_vault(iid, resolved_dir, now=t, _skip_paths=just_imported)
        return {
            "ok": True,
            "imported": int(imp["imported"]),
            "exported": int(exp["exported"]),
            "skipped": int(exp["skipped"]),
            "dir": str(root),
        }

    def status(
        self,
        iid: int,
        vault_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Сводка состояния хранилища и отслеживаемых файлов для инстанса."""
        root = self._resolve_vault_root(vault_dir)
        rows = self.store.all(
            "SELECT rel_path, content_hash, synced_ts FROM vault_sync_state WHERE instance_id=?",
            iid,
        )
        tracked = len(rows)
        last_synced = max((float(r.get("synced_ts") or 0.0) for r in rows), default=0.0)
        modified_on_disk = 0
        missing_on_disk = 0

        for r in rows:
            try:
                p = self._safe_vault_file(root, str(r["rel_path"]))
            except ValueError:
                continue
            if not p.exists():
                missing_on_disk += 1
            else:
                try:
                    dh = _content_hash(p.read_text(encoding="utf-8"))
                    if dh != str(r.get("content_hash") or ""):
                        modified_on_disk += 1
                except OSError:
                    pass

        disk_files = sum(1 for _ in root.rglob("*.md")) if root.exists() else 0
        return {
            "ok": True,
            "enabled": is_agi_enabled(self.store, "agi.vault"),
            "dir": str(root),
            "exists": root.exists(),
            "tracked_files": tracked,
            "disk_files": disk_files,
            "modified_on_disk": modified_on_disk,
            "missing_on_disk": missing_on_disk,
            "last_synced": last_synced,
        }
