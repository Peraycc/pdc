"""DeepResearcher: многошаговое глубокое исследование Пур с защитой от SSRF.

Реализует:
- pure-Python извлечение текста HTML `html_to_text` (stdlib `html.parser`, без внешних
  зависимостей) и безопасную загрузку страниц `fetch_page_text` с жёсткой проверкой SSRF
  (блокировка не-http(s) схем, localhost, приватных/loopback/link-local/CGNAT/reserved IP,
  включая DNS-проверку и редиректы), таймаутом 10с и лимитом байт;
- многошаговый цикл `investigate` / `run` (1..4 шага по `agi.research_hops`), с суточным
  лимитом `agi.max_research_day` и тумблером `agi.deep_research`:
  1) планирование поисковых запросов (`prompts.RESEARCH_PLAN_SYS`/`RESEARCH_PLAN`) с откатом на `[topic]`;
  2) поиск через `mind.search.find(q)` + опциональное чтение до 2 URL (пропускается в офлайн/FakeClock);
  3) синтез (`prompts.RESEARCH_SYNTH_SYS`/`RESEARCH_SYNTH`) с сохранением понятий и связей в
     `LearningEngine`, фактов в `EpistemicVigilance` (`source_kind='verified_search'`), ранней
     остановкой при `done=True` или закрытии пробелов, записью в `GlobalWorkspace` и публикацией
     события `"research_done"` в `CognitiveEventBus`.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .. import prompts
from ..clock import FakeClock
from ..memory import is_refusal
from ..repeats import content as content_stems, norm as norm_text
from ..search import UA, Search
from ..textutil import parse_json
from .contracts import get_mind_config, is_agi_enabled

log = logging.getLogger("cognition.research")

DEFAULT_FETCH_TIMEOUT_SEC = 10.0
DEFAULT_MAX_BYTES = 512_000
MAX_REDIRECTS = 3
MAX_HOPS_MIN = 1
MAX_HOPS_MAX = 4
MAX_QUERIES_PER_HOP = 3
MAX_URLS_PER_HOP = 2
MAX_GAPS = 8

VALID_SESSION_STATUSES: frozenset[str] = frozenset({"running", "done", "failed"})

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.I)

_BLOCKED_HOSTS: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "0.0.0.0",
    "broadcasthost",
    "metadata",
    "metadata.google.internal",
    "instance-data",
})

_BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".arpa",
    ".home.arpa",
    ".lan",
)

_SKIP_TAGS: frozenset[str] = frozenset({
    "script",
    "style",
    "noscript",
    "svg",
    "template",
    "iframe",
    "object",
    "embed",
    "canvas",
})

_BLOCK_TAGS: frozenset[str] = frozenset({
    "p",
    "div",
    "br",
    "hr",
    "li",
    "ul",
    "ol",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "tr",
    "td",
    "th",
    "article",
    "section",
    "header",
    "footer",
    "main",
    "aside",
    "blockquote",
    "pre",
    "dd",
    "dt",
})

_FALLBACK_PLAN_SYS = (
    "[RESEARCH_PLAN] Ты планировщик многошагового исследования цифрового персонажа. "
    "Возвращай строго валидный JSON по схеме, без комментариев."
)

_FALLBACK_PLAN = """[RESEARCH_PLAN] Шаг {hop} из {max_hops}.
ТЕМА ИССЛЕДОВАНИЯ: {topic}
ЧТО УЖЕ ИЗВЕСТНО: {known}
ОТКРЫТЫЕ ПРОБЕЛЫ И ВОПРОСЫ: {gaps}
Верни строго один JSON-объект:
{{"queries": ["запрос"], "focus": "...", "stop": false}}"""

_FALLBACK_SYNTH_SYS = (
    "[RESEARCH_SYNTH] Ты модуль синтеза многошагового исследования цифрового персонажа. "
    "Возвращай строго валидный JSON по схеме, без комментариев."
)

_FALLBACK_SYNTH = """[RESEARCH_SYNTH] Синтез по теме: {topic}
ПРЕДЫДУЩАЯ СВОДКА: {previous_summary}
ОТКРЫТЫЕ ПРОБЕЛЫ ДО ЭТОГО ШАГА: {gaps}
НАЙДЕННЫЕ ИСТОЧНИКИ И ФРАГМЕНТЫ: {sources}
Верни строго один JSON-объект:
{{"summary": "...", "concepts": [], "links": [], "claims": [], "gaps_left": [], "done": true}}"""


def _clean_text(val: Any, limit: int = 400) -> str:
    return " ".join(str(val or "").split()).strip()[:limit]


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on", "да")
    return False


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            pass
    return []


def _clean_str_list(raw: Any, limit: int = 8, item_max: int = 180) -> list[str]:
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        s = _clean_text(it, item_max)
        nk = norm_text(s) or s.lower()
        if s and nk not in seen:
            seen.add(nk)
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return _is_public_ip(ip.sixtofour)
        if ip.teredo is not None:
            return _is_public_ip(ip.teredo[0]) and _is_public_ip(ip.teredo[1])
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    return bool(ip.is_global)


def _try_parse_obfuscated_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Поймать десятичные/восьмеричные/шестнадцатеричные формы IPv4 (2130706433, 0x7f000001, 0177.0.0.1, 127.1)."""
    parts = host.split(".")
    if not parts or len(parts) > 4:
        return None
    if not all(re.fullmatch(r"(?:0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*)", p, re.I) for p in parts):
        return None
    vals: list[int] = []
    try:
        for p in parts:
            pl = p.lower()
            if pl.startswith("0x"):
                vals.append(int(pl, 16))
            elif len(pl) > 1 and pl.startswith("0"):
                vals.append(int(pl, 8))
            else:
                vals.append(int(pl, 10))
    except ValueError:
        return None
    if len(vals) == 1:
        num = vals[0]
        if 0 <= num <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(num)
        return None
    if any(v < 0 for v in vals):
        return None
    if len(vals) == 2 and vals[0] <= 0xFF and vals[1] <= 0xFFFFFF:
        return ipaddress.IPv4Address((vals[0] << 24) | vals[1])
    if len(vals) == 3 and vals[0] <= 0xFF and vals[1] <= 0xFF and vals[2] <= 0xFFFF:
        return ipaddress.IPv4Address((vals[0] << 24) | (vals[1] << 16) | vals[2])
    if len(vals) == 4 and all(v <= 0xFF for v in vals):
        return ipaddress.IPv4Address((vals[0] << 24) | (vals[1] << 16) | (vals[2] << 8) | vals[3])
    return None


def is_safe_public_url(url: str) -> tuple[bool, str]:
    """Проверить URL на защиту от SSRF (только публичный http/https, без localhost и приватных IP)."""
    if not isinstance(url, str):
        return False, "invalid_type"
    s = url.strip()
    if not s or len(s) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in s):
        return False, "malformed_url"
    try:
        parsed = urlparse(s)
    except ValueError:
        return False, "parse_error"

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"blocked_scheme:{scheme or 'empty'}"
    if parsed.username or parsed.password:
        return False, "blocked_userinfo"

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "missing_host"
    if host in _BLOCKED_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_SUFFIXES):
        return False, f"blocked_host:{host}"

    # Проверка стандартного IPv4 / IPv6 литерала (включая зону IPv6 вроде fe80::1%eth0).
    host_no_zone = host.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(host_no_zone)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if not _is_public_ip(ip_obj):
            return False, f"blocked_ip:{ip_obj}"
        return True, "ok"

    # Проверка обфусцированных IPv4 (2130706433, 0x7f000001, 0177.0.0.1, 127.1).
    obf_ip = _try_parse_obfuscated_ipv4(host_no_zone)
    if obf_ip is not None:
        if not _is_public_ip(obf_ip):
            return False, f"blocked_ip:{obf_ip}"
        return True, "ok"

    # Одиночное имя без точки (интранет/внутренний хост).
    if "." not in host:
        return False, f"blocked_single_label_host:{host}"

    return True, "ok"


async def _dns_is_public(host: str, port: int) -> bool:
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            return False
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False
        if not _is_public_ip(ip_obj):
            return False
    return True


class _CleanHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.body_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self.body_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if t == "title":
            self._in_title = False
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self.body_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._skip_depth > 0:
            return
        self.body_parts.append(data)


def html_to_text(raw_html: str, max_chars: int = 2500) -> tuple[str, str]:
    """Извлечь `(title, clean_text)` из HTML на чистом stdlib `html.parser` (без script/style)."""
    if not raw_html:
        return "", ""
    parser = _CleanHTMLParser()
    try:
        parser.feed(str(raw_html))
        parser.close()
    except Exception:
        cleaned = re.sub(r"<[^>]+>", " ", str(raw_html))
        return "", _clean_text(cleaned, max(0, int(max_chars)))

    title = _clean_text("".join(parser.title_parts), 200)
    raw_body = "".join(parser.body_parts)
    lines = [" ".join(line.split()) for line in raw_body.splitlines()]
    compact = "\n".join(line for line in lines if line).strip()
    lim = max(0, int(max_chars))
    if lim and len(compact) > lim:
        compact = compact[: max(1, lim - 1)].rstrip() + "…"
    elif lim == 0:
        compact = ""
    return title, compact


def _extract_urls(text: str, limit: int = MAX_URLS_PER_HOP) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in _URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?)")
        ok, _ = is_safe_public_url(u)
        if ok and u not in seen:
            seen.add(u)
            out.append(u)
            if len(out) >= limit:
                break
    return out


def _is_text_content_type(content_type: str | None) -> bool:
    if not content_type:
        return True
    ct = content_type.split(";", 1)[0].strip().lower()
    if not ct:
        return True
    return ct.startswith("text/") or ct in ("application/xhtml+xml", "application/xml", "application/json")


async def fetch_page_text(
    url: str,
    client: Any = None,
    max_chars: int = 2500,
    timeout: float = DEFAULT_FETCH_TIMEOUT_SEC,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[str, str]:
    """Безопасно скачать веб-страницу и вернуть `(title, clean_text)` с защитой от SSRF.

    - Блокирует не-http(s) схемы, `localhost`, приватные/loopback/link-local/CGNAT/reserved IP;
    - При живом запросе (`client is None`) дополнительно проверяет DNS-резолв и каждый редирект;
    - Ограничивает время ожидания (`timeout`, по умолчанию 10с) и объём читаемых байт (`max_bytes`).
    """
    ok, reason = is_safe_public_url(url)
    if not ok:
        log.debug("fetch_page_text: URL заблокирован (%s): %s", reason, str(url)[:120])
        return "", ""

    lim_bytes = max(1024, int(max_bytes))
    lim_chars = max(0, int(max_chars))
    eff_timeout = max(0.5, float(timeout))

    # Путь с переданным клиентом (в т.ч. mock/stub в офлайн-тестах).
    if client is not None:
        try:
            try:
                resp = await client.get(url, timeout=eff_timeout)
            except TypeError:
                resp = await client.get(url)
        except Exception as e:
            log.debug("fetch_page_text (client): сбой загрузки %s: %s", url[:120], str(e)[:120])
            return "", ""

        status = int(getattr(resp, "status_code", 200))
        if status < 200 or status >= 300:
            return "", ""
        headers = getattr(resp, "headers", None) or {}
        ctype = headers.get("content-type") or headers.get("Content-Type") if hasattr(headers, "get") else ""
        if not _is_text_content_type(ctype):
            return "", ""

        raw_content = getattr(resp, "content", None)
        if isinstance(raw_content, (bytes, bytearray)):
            raw_html = bytes(raw_content[:lim_bytes]).decode("utf-8", errors="replace")
        else:
            raw_html = str(getattr(resp, "text", "") or "")[:lim_bytes]
        if ctype and ctype.split(";", 1)[0].strip().lower() == "text/plain":
            return "", _clean_text(raw_html, lim_chars)
        return html_to_text(raw_html, max_chars=lim_chars)

    # Живой HTTP-запрос с DNS-проверкой и контролируемыми редиректами.
    current_url = url.strip()
    try:
        async with httpx.AsyncClient(timeout=eff_timeout, headers=UA, follow_redirects=False) as http:
            for _ in range(MAX_REDIRECTS + 1):
                ok_step, _ = is_safe_public_url(current_url)
                if not ok_step:
                    return "", ""
                parsed = urlparse(current_url)
                host = (parsed.hostname or "").strip().lower().rstrip(".")
                port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                if not await _dns_is_public(host, port):
                    return "", ""

                async with http.stream("GET", current_url) as resp:
                    status = resp.status_code
                    if status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc:
                            return "", ""
                        current_url = urljoin(current_url, loc.strip())
                        continue
                    if status < 200 or status >= 300:
                        return "", ""
                    ctype = resp.headers.get("content-type", "")
                    if not _is_text_content_type(ctype):
                        return "", ""

                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        remaining = lim_bytes - len(buf)
                        if remaining <= 0:
                            break
                        buf.extend(chunk[:remaining])
                    raw_html = buf.decode(resp.encoding or "utf-8", errors="replace")
                    if ctype.split(";", 1)[0].strip().lower() == "text/plain":
                        return "", _clean_text(raw_html, lim_chars)
                    return html_to_text(raw_html, max_chars=lim_chars)
    except Exception as e:
        log.debug("fetch_page_text: ошибка сети для %s: %s", current_url[:120], str(e)[:120])
        return "", ""
    return "", ""


class DeepResearcher:
    """Многошаговое исследование темы: план -> поиск/страницы -> синтез -> знания и события."""

    def __init__(
        self,
        store: Any,
        clock: Any,
        workspace: Any = None,
        learning: Any = None,
        epistemic: Any = None,
        event_bus: Any = None,
    ):
        self.store = store
        self.clock = clock
        self.workspace = workspace
        self.learning = learning
        self.epistemic = epistemic
        self.event_bus = event_bus

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def research_count_today(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        day_start = self.clock.local(t).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return int(
            self.store.val(
                "SELECT COUNT(*) FROM research_sessions "
                "WHERE instance_id=? AND created>=? AND status!='failed'",
                int(iid), day_start,
            ) or 0
        )

    def _is_offline_or_fake(self, iid: int, mind: Any, t: float) -> bool:
        if getattr(mind, "offline", False):
            return True
        if isinstance(self.clock, FakeClock) or type(self.clock).__name__ == "FakeClock":
            return True
        sim = getattr(mind, "sim", None)
        if sim is not None:
            if getattr(getattr(sim, "weather", None), "offline", False):
                return True
            try:
                st = sim.get(iid)
                place = sim.place_at(st, t)
                if sim.signal(place) not in ("wifi", "4g"):
                    return True
            except Exception:
                return True
        return False

    def _can_use_search(self, iid: int, mind: Any, t: float) -> bool:
        search = getattr(mind, "search", None) if mind is not None else None
        if search is None or not callable(getattr(search, "find", None)):
            return False
        if getattr(mind, "offline", False):
            return False
        # Для реального сетевого Search проверяем связь и погоду/офлайн; для тестовых StubSearch разрешаем.
        if isinstance(search, Search):
            return not self._is_offline_or_fake(iid, mind, t)
        return True

    def _resolve_learning(self, mind: Any) -> Any:
        if self.learning is not None:
            return self.learning
        cog = getattr(mind, "cognition", None) if mind is not None else None
        lrn = getattr(cog, "learning", None) if cog is not None else None
        if lrn is not None:
            return lrn
        from .learning import LearningEngine
        return LearningEngine(self.store, self.clock, workspace=self._resolve_workspace(mind))

    def _resolve_epistemic(self, mind: Any) -> Any:
        if self.epistemic is not None:
            return self.epistemic
        cog = getattr(mind, "cognition", None) if mind is not None else None
        ep = getattr(cog, "epistemic", None) if cog is not None else None
        if ep is not None:
            return ep
        from .epistemic import EpistemicVigilance
        return EpistemicVigilance(self.store, self.clock)

    def _resolve_workspace(self, mind: Any) -> Any:
        if self.workspace is not None:
            return self.workspace
        cog = getattr(mind, "cognition", None) if mind is not None else None
        return getattr(cog, "workspace", None) if cog is not None else None

    def _resolve_event_bus(self, mind: Any) -> Any:
        if self.event_bus is not None:
            return self.event_bus
        cog = getattr(mind, "cognition", None) if mind is not None else None
        return getattr(cog, "event_bus", None) if cog is not None else None

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["id"] = int(d["id"])
        d["instance_id"] = int(d["instance_id"])
        d["hops"] = int(d.get("hops") or 0)
        d["queries"] = _parse_json_list(d.get("queries"))
        d["sources"] = _parse_json_list(d.get("sources"))
        d["gaps_left"] = _parse_json_list(d.get("gaps_left"))
        d["concepts_created"] = _parse_json_list(d.get("concepts_created"))
        d["created"] = float(d.get("created") or 0.0)
        d["updated"] = float(d.get("updated") or 0.0)
        d["completed"] = float(d["completed"]) if d.get("completed") is not None else None
        return d

    async def investigate(
        self,
        iid: int,
        mind: Any,
        topic: str,
        *,
        max_hops: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Выполнить многошаговое исследование темы и сохранить результаты в память."""
        clean_topic = _clean_text(topic, 200)
        if not clean_topic:
            return None

        t = self._now(now)
        cfg = get_mind_config(self.store)

        if not force:
            if not is_agi_enabled(self.store, "agi.deep_research"):
                return None
            if cfg["agi.max_research_day"] <= 0:
                return None
            if self.research_count_today(iid, t) >= cfg["agi.max_research_day"]:
                return None

        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is None or not callable(getattr(llm, "chat", None)):
            return None

        raw_hops = max_hops if max_hops is not None else cfg["agi.research_hops"]
        try:
            hops_limit = max(MAX_HOPS_MIN, min(MAX_HOPS_MAX, int(raw_hops)))
        except (TypeError, ValueError):
            hops_limit = cfg["agi.research_hops"]

        sid = int(
            self.store.run(
                "INSERT INTO research_sessions("
                "instance_id, topic, status, hops, queries, sources, summary, gaps_left, "
                "concepts_created, created, updated, completed"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                int(iid), clean_topic, "running", 0, "[]", "[]", "", "[]", "[]", t, t, None,
            )
        )

        learning = self._resolve_learning(mind)
        epistemic = self._resolve_epistemic(mind)
        ws = self._resolve_workspace(mind)
        bus = self._resolve_event_bus(mind)

        all_queries: list[str] = []
        seen_queries: set[str] = set()
        all_sources: list[dict[str, Any]] = []
        summary = ""
        gaps_left: list[str] = []
        concepts_created: list[str] = []
        seen_concepts: set[str] = set()
        claims_created = 0
        links_created = 0
        hops_done = 0

        plan_sys = getattr(prompts, "RESEARCH_PLAN_SYS", _FALLBACK_PLAN_SYS)
        plan_tpl = getattr(prompts, "RESEARCH_PLAN", _FALLBACK_PLAN)
        synth_sys = getattr(prompts, "RESEARCH_SYNTH_SYS", _FALLBACK_SYNTH_SYS)
        synth_tpl = getattr(prompts, "RESEARCH_SYNTH", _FALLBACK_SYNTH)

        can_search = self._can_use_search(iid, mind, t)
        allow_url_fetch = not self._is_offline_or_fake(iid, mind, t)

        try:
            # Начальный контекст из уже известных понятий.
            seed_known_lines: list[str] = []
            try:
                rel_concepts = learning.relevant(iid, clean_topic, limit=3, now=t)
                for c in rel_concepts:
                    cs = _clean_text(c.get("summary") or "", 140)
                    seed_known_lines.append(f"- {c['name']}: {cs}" if cs else f"- {c['name']}")
            except Exception:
                pass

            for hop in range(1, hops_limit + 1):
                known_parts: list[str] = []
                if summary:
                    known_parts.append(summary)
                elif seed_known_lines:
                    known_parts.extend(seed_known_lines)
                known_txt = "\n".join(known_parts) or "(пока ничего не известно)"
                gaps_txt = "\n".join(f"- {g}" for g in gaps_left) or "(начальный обзор темы)"

                # 1. Планирование запросов.
                plan_prompt = plan_tpl.format(
                    hop=hop,
                    max_hops=hops_limit,
                    topic=clean_topic,
                    known=known_txt,
                    gaps=gaps_txt,
                )
                plan_data: dict[str, Any] | None = None
                try:
                    raw_plan = await llm.chat(
                        "smart",
                        [{"role": "system", "content": plan_sys}, {"role": "user", "content": plan_prompt}],
                        max_tokens=350,
                        temperature=0.35,
                        json_mode=True,
                    )
                    plan_data = parse_json(raw_plan) if raw_plan else None
                except Exception as e:
                    log.warning("исследование #%s (шаг %d): сбой планировщика: %s", sid, hop, str(e)[:140])
                    plan_data = None

                hop_queries: list[str] = []
                plan_stop = False
                if isinstance(plan_data, dict) and plan_data:
                    plan_stop = _as_bool(plan_data.get("stop", False))
                    raw_qs = plan_data.get("queries")
                    if isinstance(raw_qs, list):
                        for rq in raw_qs:
                            q = _clean_text(rq, 140)
                            nq = norm_text(q) or q.lower()
                            if q and nq not in seen_queries:
                                hop_queries.append(q)
                            if len(hop_queries) >= MAX_QUERIES_PER_HOP:
                                break
                    if plan_stop and not hop_queries:
                        if hop > 1 or summary:
                            break
                        # Если модель попросила stop на 1-м шаге без сводки — завершаем мягко.
                        break

                if not hop_queries:
                    # Фоллбек при "{}" / сбое планировщика / пустых запросах.
                    if hop == 1:
                        hop_queries = [clean_topic]
                    elif gaps_left:
                        fallback_q = _clean_text(f"{clean_topic} {gaps_left[0]}", 140)
                        nq = norm_text(fallback_q) or fallback_q.lower()
                        if fallback_q and nq not in seen_queries:
                            hop_queries = [fallback_q]
                    if not hop_queries:
                        break

                # 2. Поиск + опциональное чтение до 2 URL (в онлайне с реальными часами).
                hop_sources: list[dict[str, Any]] = []
                candidate_urls: list[str] = []
                for q in hop_queries:
                    nq = norm_text(q) or q.lower()
                    if nq not in seen_queries:
                        seen_queries.add(nq)
                        all_queries.append(q)
                    if not can_search:
                        continue
                    try:
                        found = await mind.search.find(q)
                    except Exception as e:
                        log.warning("исследование #%s: сбой поиска «%s»: %s", sid, q, str(e)[:140])
                        found = ""
                    found_txt = str(found or "").strip()
                    if found_txt:
                        entry = {"hop": hop, "query": q, "snippet": found_txt[:1400]}
                        hop_sources.append(entry)
                        all_sources.append(entry)
                        if allow_url_fetch and len(candidate_urls) < MAX_URLS_PER_HOP:
                            for u in _extract_urls(found_txt, limit=MAX_URLS_PER_HOP - len(candidate_urls)):
                                if u not in candidate_urls:
                                    candidate_urls.append(u)

                if allow_url_fetch and candidate_urls:
                    for u in candidate_urls[:MAX_URLS_PER_HOP]:
                        title, body = await fetch_page_text(u, max_chars=2000)
                        if body:
                            entry = {
                                "hop": hop,
                                "url": u,
                                "title": title,
                                "snippet": body[:1400],
                            }
                            hop_sources.append(entry)
                            all_sources.append(entry)

                # 3. Синтез результатов шага.
                src_blocks: list[str] = []
                for idx, s in enumerate(hop_sources, 1):
                    head = s.get("title") or s.get("url") or s.get("query") or f"источник {idx}"
                    src_blocks.append(f"[{idx}] {head}:\n{s.get('snippet', '')}")
                sources_txt = "\n\n".join(src_blocks)[:4000] or "(новых источников не найдено)"

                synth_prompt = synth_tpl.format(
                    topic=clean_topic,
                    previous_summary=summary or "(пока нет)",
                    gaps=gaps_txt,
                    sources=sources_txt,
                )

                synth_data: dict[str, Any] | None = None
                try:
                    raw_synth = await llm.chat(
                        "smart",
                        [{"role": "system", "content": synth_sys}, {"role": "user", "content": synth_prompt}],
                        max_tokens=1600,
                        temperature=0.35,
                        json_mode=True,
                    )
                    synth_data = parse_json(raw_synth) if raw_synth else None
                    if not isinstance(synth_data, dict) or not synth_data:
                        raw_synth2 = await llm.chat(
                            "smart",
                            [
                                {"role": "system", "content": synth_sys},
                                {
                                    "role": "user",
                                    "content": synth_prompt
                                    + "\n\n(служебно: верни компактный валидный JSON строго по схеме, сократив длинные тексты)",
                                },
                            ],
                            max_tokens=1600,
                            temperature=0.25,
                            json_mode=True,
                        )
                        synth_data = parse_json(raw_synth2) if raw_synth2 else None
                except Exception as e:
                    log.warning("исследование #%s (шаг %d): сбой синтеза: %s", sid, hop, str(e)[:140])
                    synth_data = None

                hops_done = hop
                hop_done_flag = False

                if isinstance(synth_data, dict) and synth_data:
                    new_sum = _clean_text(synth_data.get("summary") or "", 1500)
                    if new_sum and not is_refusal(new_sum):
                        summary = new_sum

                    # Сохранение понятий в LearningEngine.
                    raw_concepts = synth_data.get("concepts")
                    if isinstance(raw_concepts, list):
                        for item in raw_concepts[:6]:
                            if not isinstance(item, dict):
                                continue
                            cname = _clean_text(item.get("name") or "", 120)
                            csum = _clean_text(item.get("summary") or "", 600)
                            if not cname or is_refusal(cname) or (csum and is_refusal(csum)):
                                continue
                            cdom = str(item.get("domain") or "general").strip().lower()
                            cgaps = _clean_str_list(item.get("gaps"), limit=5, item_max=160)
                            cid = learning.learn_concept(
                                iid, cname, summary=csum, domain=cdom, gaps=cgaps,
                                source="research", now=t,
                            )
                            if cid:
                                nk = norm_text(cname) or cname.lower()
                                if nk not in seen_concepts:
                                    seen_concepts.add(nk)
                                    concepts_created.append(cname)

                    # Связи между понятиями.
                    raw_links = synth_data.get("links")
                    if isinstance(raw_links, list):
                        for litem in raw_links[:8]:
                            if not isinstance(litem, dict):
                                continue
                            src_ref = _clean_text(litem.get("src") or litem.get("from") or "", 120)
                            dst_ref = _clean_text(litem.get("dst") or litem.get("to") or "", 120)
                            if not src_ref or not dst_ref:
                                continue
                            lid = learning.link_concepts(
                                iid, src_ref, dst_ref,
                                relation=str(litem.get("relation") or "related"),
                                note=_clean_text(litem.get("note") or "", 200),
                                strength=0.68,
                                now=t,
                            )
                            if lid:
                                links_created += 1

                    # Подтверждённые факты в EpistemicVigilance (source_kind='verified_search').
                    raw_claims = synth_data.get("claims")
                    if isinstance(raw_claims, list):
                        for cl in raw_claims[:6]:
                            if isinstance(cl, dict):
                                cl_txt = _clean_text(cl.get("claim") or "", 320)
                                cl_rel = cl.get("reliability")
                                cl_ev = _clean_text(cl.get("evidence") or f"research:{clean_topic}", 320)
                            elif isinstance(cl, str):
                                cl_txt = _clean_text(cl, 320)
                                cl_rel = None
                                cl_ev = f"research:{clean_topic}"
                            else:
                                continue
                            if not cl_txt or is_refusal(cl_txt):
                                continue
                            rec = epistemic.record_claim(
                                iid, cl_txt, source_kind="verified_search",
                                reliability=cl_rel, evidence=cl_ev, now=t,
                            )
                            if rec and rec.get("id"):
                                claims_created += 1

                    gaps_left = _clean_str_list(synth_data.get("gaps_left"), limit=MAX_GAPS, item_max=180)
                    hop_done_flag = _as_bool(synth_data.get("done", False))
                else:
                    # Детерминированный мягкий фоллбек при "{}" / ошибке синтеза.
                    if not summary and hop_sources:
                        summary = _clean_text(hop_sources[0].get("snippet") or "", 400)
                    gaps_left = []
                    hop_done_flag = True

                self.store.run(
                    "UPDATE research_sessions SET hops=?, queries=?, sources=?, summary=?, "
                    "gaps_left=?, concepts_created=?, updated=? WHERE id=? AND instance_id=?",
                    hops_done,
                    json.dumps(all_queries, ensure_ascii=False),
                    json.dumps(all_sources, ensure_ascii=False),
                    summary,
                    json.dumps(gaps_left, ensure_ascii=False),
                    json.dumps(concepts_created, ensure_ascii=False),
                    t,
                    sid,
                    int(iid),
                )

                if hop_done_flag or not gaps_left:
                    break

            t_done = t if now is not None else max(t, float(self.clock.time()))
            self.store.run(
                "UPDATE research_sessions SET status='done', hops=?, queries=?, sources=?, summary=?, "
                "gaps_left=?, concepts_created=?, updated=?, completed=? WHERE id=? AND instance_id=?",
                hops_done,
                json.dumps(all_queries, ensure_ascii=False),
                json.dumps(all_sources, ensure_ascii=False),
                summary,
                json.dumps(gaps_left, ensure_ascii=False),
                json.dumps(concepts_created, ensure_ascii=False),
                t_done,
                t_done,
                sid,
                int(iid),
            )

            if ws is not None and summary:
                try:
                    ws.put(
                        iid,
                        "curiosity",
                        f"research:{sid}",
                        _clean_text(f"исследовала «{clean_topic}»: {summary[:150]}", 220),
                        salience=0.68,
                        ttl_sec=12.0 * 3600.0,
                        now=t_done,
                    )
                except Exception:
                    log.debug("не удалось обновить GlobalWorkspace после исследования #%s", sid, exc_info=True)

            if bus is not None:
                try:
                    bus.emit(
                        iid,
                        "research_done",
                        {
                            "session_id": sid,
                            "topic": clean_topic,
                            "hops": hops_done,
                            "concepts": list(concepts_created),
                            "claims_created": claims_created,
                            "summary": summary[:260],
                        },
                        source="research",
                        now=t_done,
                    )
                except Exception:
                    log.debug("не удалось отправить событие research_done для #%s", sid, exc_info=True)

            row = self.store.one(
                "SELECT * FROM research_sessions WHERE id=? AND instance_id=?",
                sid, int(iid),
            )
            out = self._row_to_dict(row) if row is not None else {
                "id": sid,
                "instance_id": int(iid),
                "topic": clean_topic,
                "status": "done",
                "hops": hops_done,
                "queries": all_queries,
                "sources": all_sources,
                "summary": summary,
                "gaps_left": gaps_left,
                "concepts_created": concepts_created,
                "created": t,
                "updated": t_done,
                "completed": t_done,
            }
            out["claims_created"] = claims_created
            out["links_created"] = links_created
            return out

        except Exception as e:
            log.warning("исследование #%s («%s») упало: %s", sid, clean_topic, str(e)[:160], exc_info=True)
            try:
                self.store.run(
                    "UPDATE research_sessions SET status='failed', updated=? WHERE id=? AND instance_id=?",
                    t if now is not None else self._now(), sid, int(iid),
                )
            except Exception:
                pass
            return None

    async def run(
        self,
        iid: int,
        mind: Any,
        topic: str,
        max_hops: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Совместимый с `DeepResearchProto.run` фасад над `investigate`."""
        return await self.investigate(iid, mind, topic, max_hops=max_hops, now=now, force=force)

    def list_sessions(
        self,
        iid: int,
        status: str | int | None = None,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Вернуть последние исследовательские сессии инстанса (поддержка обоих порядков аргументов)."""
        eff_status: str | None = None
        eff_limit = limit
        if isinstance(status, int) and not isinstance(status, bool):
            eff_limit = status
        elif isinstance(status, str) and status.strip():
            st = status.strip().lower()
            if st not in VALID_SESSION_STATUSES:
                return []
            eff_status = st

        lim = max(0, int(eff_limit))
        if lim == 0:
            return []

        if eff_status:
            rows = self.store.all(
                "SELECT * FROM research_sessions WHERE instance_id=? AND status=? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                int(iid), eff_status, lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM research_sessions WHERE instance_id=? "
                "ORDER BY created DESC, id DESC LIMIT ?",
                int(iid), lim,
            )
        return [self._row_to_dict(r) for r in rows]

    def get_session(self, iid: int, session_id: int) -> dict[str, Any] | None:
        """Получить одну исследовательскую сессию с проверкой принадлежности `instance_id`."""
        row = self.store.one(
            "SELECT * FROM research_sessions WHERE id=? AND instance_id=?",
            int(session_id), int(iid),
        )
        return self._row_to_dict(row) if row is not None else None

    def render_prompt(
        self,
        iid: int,
        query: str = "",
        max_chars: int = 320,
    ) -> str:
        """Компактный блок недавних завершённых исследований для системного промпта."""
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        sessions = self.list_sessions(iid, status="done", limit=12)
        sessions = [s for s in sessions if s.get("summary")]
        if not sessions:
            return ""

        q_stems = set(content_stems(query or ""))
        if q_stems:
            scored: list[tuple[float, dict[str, Any]]] = []
            for s in sessions:
                s_stems = set(content_stems(f"{s['topic']} {s['summary']}"))
                ov = len(q_stems & s_stems)
                if ov > 0:
                    scored.append((ov / max(1, len(q_stems)), s))
            scored.sort(key=lambda x: (-x[0], -float(x[1].get("updated") or 0.0)))
            chosen = [s for _, s in scored[:2]]
        else:
            chosen = sessions[:2]

        if not chosen:
            return ""

        header = "НЕДАВНИЕ ИССЛЕДОВАНИЯ:"
        lines = [header]
        used = len(header)
        for s in chosen:
            line = f"- {s['topic']}: {s['summary'][:140]}"
            if used + 1 + len(line) <= budget:
                lines.append(line)
                used += 1 + len(line)
            else:
                avail = budget - used - 1
                if avail >= 28 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip(" ;,.-") + "…")
                break
        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.-") + "…"
        return text
