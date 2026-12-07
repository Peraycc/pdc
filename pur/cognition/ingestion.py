"""DocumentIngestor: усвоение документов, кода, веб-страниц и PDF в долгосрочную память Пур.

Реализует без обязательных внешних зависимостей (pure Python):
- извлечение текста из PDF (`extract_pdf_text`: опциональный `pypdf` + чистый zlib/BT..ET/Tj/TJ парсер);
- очистку HTML на базе stdlib `HTMLParser` (`extract_html_text`, вырезает script/style/nav);
- нарезку текста с перекрытием (`chunk_text`);
- SSRF-безопасную валидацию и загрузку URL (`validate_url`, `fetch_url` с блокировкой
  `localhost`, `127.*`, `10.*`, `172.16-31.*`, `192.168.*`, `169.254.*`, `::1`, не-http(s) схем
  и проверкой всех редиректов и DNS-адресов);
- дедупликацию по `sha256` (`ingested_docs`), запись фрагментов для индексации `Recall`
  (`diary(kind='note')` + `facts(kind='fact', source='ingest')`), извлечение понятий в SM-2
  (`LearningEngine`), утверждений в `EpistemicVigilance`, проверку формул через `SafeSandbox`
  и отправку события `"doc_ingested"` в `EventBus`.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import logging
import re
import socket
import time
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..recall import query_terms
from ..textutil import parse_json
from .contracts import is_agi_enabled
from .epistemic import EpistemicVigilance
from .learning import LearningEngine
from .sandbox import SafeSandbox

log = logging.getLogger("cognition.ingestion")

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_FETCH_BYTES = 1_500_000
MAX_TEXT_CHARS = 120_000
MAX_LLM_CHARS = 6000
MAX_CALC_CHECKS = 2

UA_HEADER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PUR-companion/2.0"

CODE_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sql", ".json", ".yaml", ".yml",
    ".toml", ".c", ".cpp", ".cc", ".h", ".hpp", ".rs", ".go", ".java",
    ".cs", ".sh", ".ps1", ".css", ".xml", ".ini", ".cfg",
})

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
    "0.0.0.0",
})

_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\n?endstream", re.S)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,4}\s+(.+?)\s*#*$", re.M)
_CODE_DEF_RE = re.compile(r"^\s*(?:async\s+def|def|class|function|interface|type)\s+([A-Za-z_][A-Za-z0-9_]{2,50})", re.M)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n{2,}")
_DIGIT_RE = re.compile(r"\d")

_FALLBACK_INGEST_SYS = (
    "[DOC_INGEST] Ты модуль усвоения документов, кода, статей и PDF-текстов. "
    "Возвращай строго валидный JSON-объект по схеме без комментариев."
)

_FALLBACK_INGEST = """[DOC_INGEST] Разбор и усвоение материала.
Заголовок: {title}
Тип источника: {source_type}
ТЕКСТ МАТЕРИАЛА:
{text}
Верни строго один JSON-объект:
{{"title": "...", "summary": "...", "concepts": [], "claims": [], "calc_expressions": []}}"""


def _clean_line(text: Any, limit: int = 300) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _decode_bytes(data: bytes) -> str:
    if not data:
        return ""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data[3:].decode("utf-8")
        except UnicodeDecodeError:
            pass
    if data.startswith((b"\xfe\xff", b"\xff\xfe")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Pure-Python PDF text extractor
# ---------------------------------------------------------------------------

def _decode_pdf_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\xfe\xff"):
        try:
            return raw[2:].decode("utf-16-be", errors="ignore")
        except Exception:
            pass
    if raw.startswith(b"\xff\xfe"):
        try:
            return raw[2:].decode("utf-16-le", errors="ignore")
        except Exception:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("cp1251")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="ignore")


def _parse_pdf_literal(buf: bytes, start: int) -> tuple[bytes, int]:
    """Разобрать PDF-строку `(...)` начиная с позиции '(' -> (raw_bytes, next_index)."""
    n = len(buf)
    i = start + 1
    depth = 1
    out = bytearray()
    while i < n and depth > 0:
        ch = buf[i]
        if ch == 0x5C:  # '\'
            i += 1
            if i >= n:
                break
            nxt = buf[i]
            if nxt == ord("n"):
                out.append(0x0A)
            elif nxt == ord("r"):
                out.append(0x0D)
            elif nxt == ord("t"):
                out.append(0x09)
            elif nxt == ord("b"):
                out.append(0x08)
            elif nxt == ord("f"):
                out.append(0x0C)
            elif nxt in (0x28, 0x29, 0x5C):  # ( ) \
                out.append(nxt)
            elif nxt == 0x0D:
                if i + 1 < n and buf[i + 1] == 0x0A:
                    i += 1
            elif nxt == 0x0A:
                pass
            elif 0x30 <= nxt <= 0x37:  # octal \ddd
                oct_digits = [nxt]
                for _ in range(2):
                    if i + 1 < n and 0x30 <= buf[i + 1] <= 0x37:
                        i += 1
                        oct_digits.append(buf[i])
                    else:
                        break
                val = int(bytes(oct_digits), 8) & 0xFF
                out.append(val)
            else:
                out.append(nxt)
            i += 1
        elif ch == 0x28:  # '('
            depth += 1
            out.append(ch)
            i += 1
        elif ch == 0x29:  # ')'
            depth -= 1
            if depth > 0:
                out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return bytes(out), i


def _parse_pdf_hex(buf: bytes, start: int) -> tuple[bytes, int]:
    """Разобрать PDF hex-строку `<...>` начиная с позиции '<' -> (raw_bytes, next_index)."""
    end = buf.find(b">", start + 1)
    if end == -1:
        return b"", len(buf)
    hex_body = re.sub(rb"\s+", b"", buf[start + 1 : end])
    if not hex_body:
        return b"", end + 1
    if len(hex_body) % 2 == 1:
        hex_body += b"0"
    try:
        return bytes.fromhex(hex_body.decode("ascii")), end + 1
    except ValueError:
        return b"", end + 1


def _extract_pdf_operators(content: bytes) -> list[str]:
    """Извлечь текстовые фрагменты из PDF content stream (BT..ET, Tj, TJ, ', ")."""
    if not content:
        return []
    blocks = re.findall(rb"\bBT\b(.*?)\bET\b", content, re.S)
    targets = blocks if blocks else [content]

    chunks: list[str] = []
    for block in targets:
        n = len(block)
        i = 0
        operands: list[tuple[str, Any]] = []
        block_parts: list[str] = []

        while i < n:
            ch = block[i]
            # Пробелы
            if ch in (0x00, 0x09, 0x0A, 0x0C, 0x0D, 0x20):
                i += 1
                continue
            # Комментарий %...
            if ch == 0x25:
                nl = block.find(b"\n", i)
                i = n if nl == -1 else nl + 1
                continue
            # Литеральная строка (...)
            if ch == 0x28:
                raw, i = _parse_pdf_literal(block, i)
                operands.append(("str", raw))
                continue
            # Hex-строка <...> (но не словарь <<...>>)
            if ch == 0x3C:
                if i + 1 < n and block[i + 1] == 0x3C:
                    i += 2
                    continue
                raw, i = _parse_pdf_hex(block, i)
                operands.append(("str", raw))
                continue
            if ch == 0x3E:
                i += 2 if (i + 1 < n and block[i + 1] == 0x3E) else 1
                continue
            # Массив [...] для TJ
            if ch == 0x5B:
                i += 1
                arr_items: list[tuple[str, Any]] = []
                while i < n:
                    ac = block[i]
                    if ac == 0x5D:  # ']'
                        i += 1
                        break
                    if ac in (0x00, 0x09, 0x0A, 0x0C, 0x0D, 0x20):
                        i += 1
                    elif ac == 0x28:
                        raw, i = _parse_pdf_literal(block, i)
                        arr_items.append(("str", raw))
                    elif ac == 0x3C and not (i + 1 < n and block[i + 1] == 0x3C):
                        raw, i = _parse_pdf_hex(block, i)
                        arr_items.append(("str", raw))
                    else:
                        j = i
                        while j < n and block[j] not in (
                            0x00, 0x09, 0x0A, 0x0C, 0x0D, 0x20, 0x28, 0x3C, 0x5D,
                        ):
                            j += 1
                        tok = block[i:j]
                        try:
                            arr_items.append(("num", float(tok)))
                        except ValueError:
                            pass
                        i = max(j, i + 1)
                operands.append(("arr", arr_items))
                continue
            # Обычный токен (имя, число или оператор)
            j = i
            while j < n and block[j] not in (
                0x00, 0x09, 0x0A, 0x0C, 0x0D, 0x20, 0x28, 0x29, 0x3C, 0x3E, 0x5B, 0x5D, 0x25,
            ):
                j += 1
            tok = block[i:j]
            i = max(j, i + 1)
            if not tok:
                continue

            if tok in (b"Tj", b"'", b'"'):
                if tok in (b"'", b'"') and block_parts and not block_parts[-1].endswith("\n"):
                    block_parts.append("\n")
                for kind, val in reversed(operands):
                    if kind == "str":
                        txt = _decode_pdf_bytes(val)
                        if txt:
                            block_parts.append(txt)
                        break
                operands.clear()
            elif tok == b"TJ":
                for kind, val in reversed(operands):
                    if kind == "arr":
                        buf_s: list[str] = []
                        for ak, av in val:
                            if ak == "str":
                                s = _decode_pdf_bytes(av)
                                if s:
                                    buf_s.append(s)
                            elif ak == "num" and av < -120.0:
                                if buf_s and not buf_s[-1].endswith((" ", "\n", "\t")):
                                    buf_s.append(" ")
                        joined = "".join(buf_s)
                        if joined:
                            block_parts.append(joined)
                        break
                operands.clear()
            elif tok in (b"T*", b"Td", b"TD", b"Tm"):
                if block_parts and not block_parts[-1].endswith("\n"):
                    block_parts.append("\n")
                operands.clear()
            else:
                try:
                    operands.append(("num", float(tok)))
                except ValueError:
                    operands.clear()

        if block_parts:
            chunks.append("".join(block_parts))
    return chunks


def _sanitize_extracted_text(text: str) -> str:
    if not text:
        return ""
    cleaned_chars: list[str] = []
    for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
        code = ord(ch)
        if ch in ("\n", "\t") or (code >= 32 and code != 127):
            cleaned_chars.append(ch)
    cleaned = "".join(cleaned_chars)
    lines = [" ".join(line.split()) for line in cleaned.split("\n")]
    out_lines: list[str] = []
    prev_empty = False
    for ln in lines:
        if not ln:
            if out_lines and not prev_empty:
                out_lines.append("")
                prev_empty = True
        else:
            out_lines.append(ln)
            prev_empty = False
    return "\n".join(out_lines).strip()


def _extract_pdf_text_pure(data: bytes) -> str:
    """Чистый pure-Python экстрактор текста из PDF (zlib FlateDecode + BT..ET/Tj/TJ)."""
    if not data or not isinstance(data, (bytes, bytearray)):
        return ""
    raw = bytes(data)
    parts: list[str] = []

    for m in _STREAM_RE.finditer(raw):
        stream_bytes = m.group(1)
        if not stream_bytes:
            continue
        header_window = raw[max(0, m.start() - 240) : m.start()]
        is_flate = b"/FlateDecode" in header_window or (
            len(stream_bytes) >= 2 and stream_bytes[0] == 0x78 and stream_bytes[1] in (0x01, 0x5E, 0x9C, 0xDA)
        )
        decoded_stream: bytes | None = None
        if is_flate:
            for wb in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
                try:
                    decoded_stream = zlib.decompress(stream_bytes, wb)
                    break
                except zlib.error:
                    continue
        if decoded_stream is None and not is_flate:
            decoded_stream = stream_bytes
        if decoded_stream and (
            b"Tj" in decoded_stream
            or b"TJ" in decoded_stream
            or b"BT" in decoded_stream
            or b"'" in decoded_stream
        ):
            parts.extend(_extract_pdf_operators(decoded_stream))

    if not parts and (b"BT" in raw or b"Tj" in raw or b"TJ" in raw):
        parts.extend(_extract_pdf_operators(raw))

    return _sanitize_extracted_text("\n".join(parts))


def extract_pdf_text(data: bytes) -> str:
    """Извлечь читаемый текст из PDF (опциональный `pypdf` с чистым pure-Python фоллбеком)."""
    if not data or not isinstance(data, (bytes, bytearray)):
        return ""
    raw = bytes(data)
    try:
        import pypdf  # type: ignore[import-not-found]

        reader = pypdf.PdfReader(io.BytesIO(raw))
        pages = [page.extract_text() or "" for page in reader.pages]
        txt = _sanitize_extracted_text("\n\n".join(pages))
        if txt:
            return txt
    except Exception:
        pass
    return _extract_pdf_text_pure(raw)


# ---------------------------------------------------------------------------
# Pure-Python HTML text extractor
# ---------------------------------------------------------------------------

class _CleanHTMLParser(HTMLParser):
    _SKIP_TAGS = frozenset({"script", "style", "noscript", "nav", "svg", "template", "iframe"})
    _BLOCK_TAGS = frozenset({
        "p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6",
        "tr", "td", "th", "section", "article", "blockquote", "pre", "hr",
    })

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = True
        elif t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = False
        elif t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def extract_html_text(html_str: str) -> tuple[str, str]:
    """Очистить HTML (stdlib HTMLParser, без script/style/nav) -> `(title, clean_text)`."""
    if not html_str:
        return "", ""
    parser = _CleanHTMLParser()
    try:
        parser.feed(str(html_str))
        parser.close()
    except Exception:
        pass
    title = _clean_line("".join(parser.title_parts), 200)
    body = _sanitize_extracted_text("".join(parser.text_parts))
    return title, body


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def chunk_text(
    text: str,
    chunk_size: int = 800,
    overlap: int = 100,
    max_chunks: int = 12,
) -> list[str]:
    """Нарезать текст на перекрывающиеся фрагменты по границам абзацев/предложений."""
    clean = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not clean:
        return []
    size = max(50, int(chunk_size))
    ov = max(0, min(int(overlap), size // 2))
    cap = max(1, int(max_chunks))

    chunks: list[str] = []
    n = len(clean)
    pos = 0
    while pos < n and len(chunks) < cap:
        end = min(n, pos + size)
        if end < n:
            min_cut = pos + int(size * 0.6)
            cut = -1
            for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
                idx = clean.rfind(sep, min_cut, end)
                if idx != -1:
                    cut = idx + len(sep)
                    break
            if cut > pos:
                end = cut
        piece = clean[pos:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        next_pos = end - ov
        if next_pos <= pos:
            next_pos = end
        pos = next_pos
    return chunks


# ---------------------------------------------------------------------------
# SSRF-safe URL validation & fetcher
# ---------------------------------------------------------------------------

def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return False
    return True


def _try_parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = host.strip().strip("[]")
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    # Защита от целочисленных/восьмеричных/шестнадцатеричных форм IPv4 (например http://2130706433)
    if cleaned.isdigit():
        try:
            v = int(cleaned)
            if 0 <= v <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(v)
        except ValueError:
            pass
    try:
        packed = socket.inet_aton(cleaned)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def validate_url(url: str, *, resolve_dns: bool = False) -> tuple[bool, str]:
    """Проверить URL на защиту от SSRF (только http/https и публичные хосты/IP)."""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        return False, "empty_or_too_long_url"
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return False, "invalid_url"

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"forbidden_scheme:{scheme or 'none'}"

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "missing_host"
    if host in _BLOCKED_HOSTNAMES or host.endswith((".localhost", ".local", ".internal")):
        return False, f"blocked_host:{host}"

    ip_literal = _try_parse_ip(host)
    if ip_literal is not None:
        if not _is_public_ip(ip_literal):
            return False, f"blocked_ip:{ip_literal}"
        return True, ""

    if resolve_dns:
        port = parsed.port or (443 if scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror:
            return False, f"dns_resolution_failed:{host}"
        if not infos:
            return False, f"dns_empty:{host}"
        for info in infos:
            addr_str = info[4][0]
            try:
                ip_obj = ipaddress.ip_address(addr_str.split("%", 1)[0])
            except ValueError:
                return False, f"invalid_resolved_ip:{addr_str}"
            if not _is_public_ip(ip_obj):
                return False, f"blocked_resolved_ip:{ip_obj}"

    return True, ""


def _urllib_fetch_once(url: str, timeout: float, max_bytes: int) -> tuple[int, dict[str, str], bytes]:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA_HEADER})
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            headers = {k.lower(): v for k, v in resp.headers.items()}
            data = resp.read(max_bytes + 1)
            return status, headers, data[:max_bytes]
    except urllib.error.HTTPError as e:
        headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        return int(e.code), headers, b""


async def fetch_url(
    url: str,
    *,
    timeout: float = 12.0,
    max_bytes: int = MAX_FETCH_BYTES,
    max_redirects: int = 3,
) -> tuple[bytes, str, str]:
    """SSRF-безопасная загрузка URL -> `(content_bytes, content_type, final_url)`."""
    current = str(url or "").strip()
    cap = max(1024, int(max_bytes))

    for _ in range(max_redirects + 1):
        ok, reason = validate_url(current, resolve_dns=True)
        if not ok:
            raise ValueError(f"SSRF blocked: {reason}")

        status = 0
        headers: dict[str, str] = {}
        body = b""
        try:
            import httpx  # type: ignore[import-not-found]

            async with httpx.AsyncClient(
                timeout=timeout,
                headers={"User-Agent": UA_HEADER},
                follow_redirects=False,
            ) as client:
                async with client.stream("GET", current) as resp:
                    status = int(resp.status_code)
                    headers = {k.lower(): v for k, v in resp.headers.items()}
                    if status in (301, 302, 303, 307, 308):
                        loc = headers.get("location") or ""
                        if not loc:
                            raise ValueError("empty_redirect_location")
                        current = urllib.parse.urljoin(current, loc)
                        continue
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) >= cap:
                            break
                    body = bytes(buf[:cap])
        except ImportError:
            status, headers, body = await asyncio.to_thread(_urllib_fetch_once, current, timeout, cap)
            if status in (301, 302, 303, 307, 308):
                loc = headers.get("location") or ""
                if not loc:
                    raise ValueError("empty_redirect_location")
                current = urllib.parse.urljoin(current, loc)
                continue

        if status < 200 or status >= 300:
            raise ValueError(f"http_error:{status}")
        ctype = (headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        return body, ctype, current

    raise ValueError("too_many_redirects")


# ---------------------------------------------------------------------------
# Deterministic offline extraction fallback
# ---------------------------------------------------------------------------

def _deterministic_extract(
    text: str,
    title: str,
    source_type: str,
) -> dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    headings = [_clean_line(m.group(1), 100) for m in _HEADING_RE.finditer(text)]

    resolved_title = _clean_line(title, 140)
    if not resolved_title:
        if headings:
            resolved_title = headings[0]
        elif lines:
            resolved_title = _clean_line(lines[0].lstrip("#*- "), 120)
        else:
            resolved_title = "Документ"

    # Сводка — первые 2–3 содержательных предложения.
    sents = [
        _clean_line(s, 220)
        for s in _SENTENCE_SPLIT_RE.split(text)
        if len(_clean_line(s, 220)) >= 20
    ]
    summary = " ".join(sents[:3])[:450] if sents else _clean_line(text, 400)

    domain = "tech" if source_type == "code" else "general"
    concepts: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    def _add_concept(name: str, c_sum: str, c_dom: str = domain) -> None:
        clean_n = _clean_line(name, 80)
        key = clean_n.lower()
        if len(clean_n) < 3 or key in seen_names or len(concepts) >= 5:
            return
        seen_names.add(key)
        concepts.append({
            "name": clean_n,
            "domain": c_dom,
            "summary": _clean_line(c_sum, 240),
            "gaps": [],
        })

    # 1. Заголовки Markdown.
    for h in headings[:5]:
        _add_concept(h, summary[:180])

    # 2. Определения функций/классов в коде.
    if source_type == "code":
        for m in _CODE_DEF_RE.finditer(text):
            sym = m.group(1)
            _add_concept(sym, f"Определение `{sym}` из исходного кода ({resolved_title}).", "tech")

    # 3. Частотные ключевые термины, если заголовков мало.
    if len(concepts) < 2:
        words = re.findall(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_-]{3,32}", text)
        counts: Counter[str] = Counter()
        canon: dict[str, str] = {}
        allowed_stems = set(query_terms(text, limit=30))
        for w in words:
            lw = w.lower().replace("ё", "е")
            if lw in ("this", "that", "with", "from", "return", "import", "none", "true", "false"):
                continue
            if any(lw.startswith(st) for st in allowed_stems) or (w[0].isupper() and len(w) >= 4):
                counts[lw] += 1
                canon.setdefault(lw, w)
        for lw, _ in counts.most_common(4):
            _add_concept(canon[lw], summary[:180])

    # 4. Фактические утверждения (предложения с числами/фактами).
    claims: list[dict[str, Any]] = []
    for s in sents:
        if _DIGIT_RE.search(s) and 16 <= len(s) <= 240:
            claims.append({"claim": s, "reliability": 0.6})
            if len(claims) >= 3:
                break

    return {
        "title": resolved_title,
        "summary": summary,
        "concepts": concepts,
        "claims": claims,
        "calc_expressions": [],
    }


# ---------------------------------------------------------------------------
# DocumentIngestor
# ---------------------------------------------------------------------------

class DocumentIngestor:
    """Усвоение текстов, кода, PDF и веб-страниц в знания Пур (SM-2, эпистемика, Recall)."""

    def __init__(
        self,
        store: Any,
        clock: Any = None,
        learning: Any = None,
        epistemic: Any = None,
        sandbox: Any = None,
        event_bus: Any = None,
        fetcher: Any = None,
    ):
        self.store = store
        self.clock = clock
        self.learning = learning
        self.epistemic = epistemic
        self.sandbox = sandbox
        self.event_bus = event_bus
        self.fetcher = fetcher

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

    def _day_str(self, ts: float) -> str:
        if self.clock is not None and callable(getattr(self.clock, "local", None)):
            try:
                return self.clock.local(ts).strftime("%Y-%m-%d")
            except Exception:
                pass
        return time.strftime("%Y-%m-%d", time.gmtime(ts))

    def _resolve_deps(self, mind: Any) -> tuple[Any, Any, Any, Any]:
        cog = getattr(mind, "cognition", None) if mind is not None else None
        learning = self.learning or (getattr(cog, "learning", None) if cog is not None else None)
        if learning is None and self._has_table("concepts"):
            learning = LearningEngine(self.store, self.clock)
        epistemic = self.epistemic or (getattr(cog, "epistemic", None) if cog is not None else None)
        if epistemic is None and self._has_table("epistemic_claims"):
            epistemic = EpistemicVigilance(self.store, self.clock)
        sandbox = self.sandbox or (getattr(cog, "sandbox", None) if cog is not None else None)
        if sandbox is None:
            sandbox = SafeSandbox()
        bus = self.event_bus or (getattr(cog, "event_bus", None) if cog is not None else None)
        return learning, epistemic, sandbox, bus

    def _enrich_doc_row(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        raw_c = d.get("concepts_extracted")
        if isinstance(raw_c, str):
            try:
                parsed = json.loads(raw_c)
                d["concepts_extracted"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                d["concepts_extracted"] = []
        elif not isinstance(raw_c, list):
            d["concepts_extracted"] = []
        return d

    async def _llm_extract(
        self,
        mind: Any,
        text: str,
        title: str,
        source_type: str,
    ) -> dict[str, Any] | None:
        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is None or not callable(getattr(llm, "chat", None)):
            return None
        sys_prompt = getattr(prompts, "DOC_INGEST_SYS", _FALLBACK_INGEST_SYS)
        user_tpl = getattr(prompts, "DOC_INGEST", _FALLBACK_INGEST)
        user_prompt = user_tpl.format(
            title=title or "(без заголовка)",
            source_type=source_type,
            text=text[:MAX_LLM_CHARS],
        )
        try:
            raw = await llm.chat(
                "smart",
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=700,
                temperature=0.25,
                json_mode=True,
            )
        except Exception as e:
            log.warning("усвоение документа: сбой модели, откат на эвристику: %s", str(e)[:140])
            return None

        data = parse_json(raw) if raw else None
        if not isinstance(data, dict) or not data:
            return None
        summ = _clean_line(data.get("summary") or "", 600)
        if summ and is_refusal(summ):
            return None
        if not summ and not data.get("concepts") and not data.get("claims"):
            return None
        return data

    def _store_recall_snippets(
        self,
        iid: int,
        title: str,
        summary: str,
        chunks: list[str],
        t: float,
    ) -> None:
        # 1. Краткая заметка в diary(kind='note') (индексируется Recall FTS5/embeddings).
        if self._has_table("diary") and summary:
            note_txt = _clean_line(f"[{title}] {summary}", 700)
            self.store.run(
                "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                iid, None, "note", self._day_str(t), note_txt, t,
            )

        # 2. Компактные сниппеты фрагментов в facts(kind='fact', source='ingest').
        if self._has_table("facts"):
            for ch in chunks[:4]:
                snippet = _clean_line(f"[{title}] {ch[:320]}", 380)
                if len(snippet) < 12:
                    continue
                exists = self.store.val(
                    "SELECT id FROM facts WHERE instance_id=? AND source='ingest' "
                    "AND replaced_by IS NULL AND text=? LIMIT 1",
                    iid, snippet,
                )
                if not exists:
                    self.store.run(
                        "INSERT INTO facts(instance_id, about, text, source, ts, kind, importance) "
                        "VALUES(?,?,?,?,?,?,?)",
                        iid, None, snippet, "ingest", t, "fact", 2,
                    )

    async def ingest_text(
        self,
        iid: int,
        mind_or_text: Any = None,
        text: str | None = None,
        title: str = "",
        source_type: str = "text",
        source_ref: str = "",
        now: float | None = None,
        *,
        mind: Any = None,
    ) -> dict[str, Any]:
        """Усвоить текст/код: дедупликация sha256, чанкинг, SM-2 понятия, утверждения и песочница."""
        # Совместимость с DocumentIngestorProto(iid, mind, text, ...) и брифом (iid, text, ..., mind=...).
        if isinstance(mind_or_text, str) and text is None:
            raw_text = mind_or_text
            resolved_mind = mind
        else:
            resolved_mind = mind if mind is not None else mind_or_text
            raw_text = text if text is not None else ""

        if not is_agi_enabled(self.store, "agi.ingestion"):
            return {"ok": False, "id": 0, "error": "ingestion_disabled", "dedup": False}

        clean = _sanitize_extracted_text(str(raw_text or ""))[:MAX_TEXT_CHARS]
        if not clean:
            return {"ok": False, "id": 0, "error": "empty_text", "dedup": False}

        t = self._now(now)
        src_type = _clean_line(source_type or "text", 32).lower() or "text"
        src_ref = _clean_line(source_ref or "inline", 300) or "inline"
        content_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()

        # 1. Дедупликация по (instance_id, content_hash).
        existing = self.store.one(
            "SELECT * FROM ingested_docs WHERE instance_id=? AND content_hash=?",
            iid, content_hash,
        )
        if existing is not None:
            out = self._enrich_doc_row(existing)
            out["dedup"] = True
            out["ok"] = True
            return out

        # 2. Чанкинг.
        chunks = chunk_text(clean, chunk_size=800, overlap=100, max_chunks=12)

        # 3. Извлечение (smart-LLM + детерминированный фоллбек).
        fallback = _deterministic_extract(clean, title, src_type)
        llm_data = await self._llm_extract(resolved_mind, clean, title or fallback["title"], src_type)
        extracted = llm_data if llm_data is not None else fallback

        final_title = _clean_line(extracted.get("title") or title or fallback["title"], 140) or "Документ"
        final_summary = _clean_line(extracted.get("summary") or fallback["summary"], 600)

        learning, epistemic, sandbox, bus = self._resolve_deps(resolved_mind)

        # 4. Сохранение понятий в LearningEngine (SM-2).
        concepts_raw = extracted.get("concepts") if isinstance(extracted.get("concepts"), list) else []
        if not concepts_raw and fallback["concepts"]:
            concepts_raw = fallback["concepts"]
        concepts_extracted: list[str] = []
        if learning is not None:
            for item in concepts_raw[:6]:
                if isinstance(item, str):
                    cname, csum, cdom, cgaps = item, final_summary[:180], "general", []
                elif isinstance(item, dict):
                    cname = str(item.get("name") or "").strip()
                    csum = str(item.get("summary") or "").strip()
                    cdom = str(item.get("domain") or ("tech" if src_type == "code" else "general")).strip()
                    cgaps = item.get("gaps") if isinstance(item.get("gaps"), list) else []
                else:
                    continue
                if len(cname) < 2 or is_refusal(cname):
                    continue
                cid = learning.learn_concept(
                    iid,
                    cname,
                    summary=csum or final_summary[:180],
                    domain=cdom,
                    gaps=cgaps,
                    source=f"ingest:{src_type}",
                    now=t,
                )
                if cid:
                    concepts_extracted.append(_clean_line(cname, 120))

        # 5. Запись проверяемых утверждений в EpistemicVigilance.
        claims_raw = extracted.get("claims") if isinstance(extracted.get("claims"), list) else []
        claims_recorded: list[dict[str, Any]] = []
        if epistemic is not None:
            for item in claims_raw[:5]:
                if isinstance(item, str):
                    ctext, crel = item, 0.6
                elif isinstance(item, dict):
                    ctext = str(item.get("claim") or "").strip()
                    crel = item.get("reliability", 0.6)
                else:
                    continue
                if len(ctext) < 6 or is_refusal(ctext):
                    continue
                rec = epistemic.record_claim(
                    iid,
                    ctext,
                    source_kind="own_inference",
                    reliability=crel,
                    now=t,
                )
                if rec.get("id"):
                    claims_recorded.append(rec)

        # 6. Опциональная проверка до 2 числовых выражений через SafeSandbox.
        calc_raw = extracted.get("calc_expressions") if isinstance(extracted.get("calc_expressions"), list) else []
        calc_results: list[dict[str, Any]] = []
        if sandbox is not None and is_agi_enabled(self.store, "agi.sandbox"):
            for expr in calc_raw[:MAX_CALC_CHECKS]:
                expr_s = str(expr or "").strip()
                if not expr_s or len(expr_s) > 300:
                    continue
                res = sandbox.evaluate(expr_s)
                calc_results.append({"expr": expr_s, **res})
                if res.get("ok") and res.get("result") and epistemic is not None:
                    epistemic.record_claim(
                        iid,
                        f"Расчёт из «{final_title}»: {expr_s} = {res['result']}",
                        source_kind="sandbox_calc",
                        reliability=0.95,
                        now=t,
                    )

        # 7. Запись заметки и сниппетов для поиска через Recall.
        self._store_recall_snippets(iid, final_title, final_summary, chunks, t)

        # 8. Регистрация документа в ingested_docs.
        doc_id = self.store.run(
            "INSERT INTO ingested_docs("
            "instance_id, source_type, source_ref, content_hash, title, summary, "
            "chunks_count, concepts_extracted, ts"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            iid,
            src_type,
            src_ref,
            content_hash,
            final_title,
            final_summary,
            len(chunks),
            json.dumps(concepts_extracted, ensure_ascii=False),
            t,
        )

        # 9. Событие на EventBus (если подключён).
        if bus is not None and callable(getattr(bus, "emit", None)):
            try:
                bus.emit(
                    iid,
                    "doc_ingested",
                    {
                        "doc_id": int(doc_id),
                        "title": final_title,
                        "source_type": src_type,
                        "source_ref": src_ref,
                        "chunks_count": len(chunks),
                        "concepts_extracted": concepts_extracted,
                    },
                    source="ingestion",
                    now=t,
                )
            except Exception:
                log.debug("не удалось отправить событие doc_ingested", exc_info=True)

        row = self.store.one(
            "SELECT * FROM ingested_docs WHERE id=? AND instance_id=?",
            doc_id, iid,
        )
        out = self._enrich_doc_row(row) if row is not None else {
            "id": int(doc_id),
            "instance_id": int(iid),
            "source_type": src_type,
            "source_ref": src_ref,
            "content_hash": content_hash,
            "title": final_title,
            "summary": final_summary,
            "chunks_count": len(chunks),
            "concepts_extracted": concepts_extracted,
            "ts": t,
        }
        out["dedup"] = False
        out["ok"] = True
        out["claims_recorded"] = claims_recorded
        out["calc_results"] = calc_results
        return out

    async def ingest_bytes(
        self,
        iid: int,
        data: bytes,
        filename: str,
        mind: Any = None,
        now: float | None = None,
        *,
        source_ref: str = "",
    ) -> dict[str, Any]:
        """Распознать и усвоить файл из байтов (.pdf, исходный код, .html, .md/.txt)."""
        if not data:
            return {"ok": False, "id": 0, "error": "empty_bytes", "dedup": False}
        if len(data) > MAX_FILE_BYTES:
            return {"ok": False, "id": 0, "error": "file_too_large", "dedup": False}

        fname = str(filename or "document.txt").strip() or "document.txt"
        ext = Path(fname).suffix.lower()
        title = Path(fname).stem or fname

        if ext == ".pdf" or data[:5] == b"%PDF-":
            extracted_text = extract_pdf_text(data)
            src_type = "pdf"
        elif ext in (".html", ".htm"):
            html_title, extracted_text = extract_html_text(_decode_bytes(data))
            if html_title:
                title = html_title
            src_type = "html"
        elif ext in CODE_EXTENSIONS:
            extracted_text = _decode_bytes(data)
            src_type = "code"
        else:
            extracted_text = _decode_bytes(data)
            src_type = "file"

        if not extracted_text.strip():
            return {"ok": False, "id": 0, "error": "no_extractable_text", "dedup": False}

        return await self.ingest_text(
            iid,
            extracted_text,
            title=title,
            source_type=src_type,
            source_ref=source_ref or fname,
            now=now,
            mind=mind,
        )

    async def ingest_file(
        self,
        iid: int,
        mind_or_path: Any,
        path: str | Path | None = None,
        now: float | None = None,
        *,
        mind: Any = None,
    ) -> dict[str, Any]:
        """Усвоить локальный файл с диска (поддерживает сигнатуру DocumentIngestorProto)."""
        if isinstance(mind_or_path, (str, Path)) and (path is None or not isinstance(path, (str, Path))):
            resolved_path = Path(mind_or_path)
            resolved_mind = mind if mind is not None else (path if path is not None else None)
        else:
            resolved_mind = mind if mind is not None else mind_or_path
            resolved_path = Path(path) if path is not None else Path("")

        if not str(resolved_path) or not resolved_path.is_file():
            return {"ok": False, "id": 0, "error": "file_not_found", "dedup": False}
        size = resolved_path.stat().st_size
        if size > MAX_FILE_BYTES:
            return {"ok": False, "id": 0, "error": "file_too_large", "dedup": False}
        data = resolved_path.read_bytes()
        return await self.ingest_bytes(
            iid,
            data,
            resolved_path.name,
            mind=resolved_mind,
            now=now,
            source_ref=str(resolved_path),
        )

    async def ingest_url(
        self,
        iid: int,
        mind_or_url: Any,
        url: str | None = None,
        now: float | None = None,
        *,
        mind: Any = None,
    ) -> dict[str, Any]:
        """SSRF-безопасно загрузить страницу/PDF/текст по URL и усвоить в память."""
        if isinstance(mind_or_url, str) and (url is None or not isinstance(url, str)):
            target_url = mind_or_url.strip()
            resolved_mind = mind if mind is not None else (url if url is not None else None)
        else:
            resolved_mind = mind if mind is not None else mind_or_url
            target_url = str(url or "").strip()

        if not is_agi_enabled(self.store, "agi.ingestion"):
            return {"ok": False, "id": 0, "error": "ingestion_disabled", "dedup": False}

        ok_url, reason = validate_url(target_url, resolve_dns=False)
        if not ok_url:
            return {"ok": False, "id": 0, "error": f"ssrf_blocked:{reason}", "dedup": False}

        fetcher = self.fetcher or fetch_url
        try:
            fetched = await fetcher(target_url)
        except Exception as e:
            return {"ok": False, "id": 0, "error": str(e)[:240], "dedup": False}

        if isinstance(fetched, tuple):
            raw_bytes = fetched[0] if len(fetched) >= 1 else b""
            ctype = str(fetched[1] if len(fetched) >= 2 else "").lower()
            final_url = str(fetched[2] if len(fetched) >= 3 else target_url)
        elif isinstance(fetched, bytes):
            raw_bytes, ctype, final_url = fetched, "text/html", target_url
        else:
            raw_bytes, ctype, final_url = str(fetched).encode("utf-8"), "text/html", target_url

        if "pdf" in ctype or raw_bytes[:5] == b"%PDF-" or final_url.lower().endswith(".pdf"):
            text = extract_pdf_text(raw_bytes)
            title = Path(urllib.parse.urlparse(final_url).path).stem or "PDF"
            src_type = "pdf"
        elif "html" in ctype or b"<html" in raw_bytes[:1024].lower() or b"<body" in raw_bytes[:1024].lower():
            title, text = extract_html_text(_decode_bytes(raw_bytes))
            src_type = "url"
        else:
            text = _decode_bytes(raw_bytes)
            title = Path(urllib.parse.urlparse(final_url).path).name or urllib.parse.urlparse(final_url).netloc
            src_type = "url"

        if not text.strip():
            return {"ok": False, "id": 0, "error": "empty_url_content", "dedup": False}

        return await self.ingest_text(
            iid,
            text,
            title=title,
            source_type=src_type,
            source_ref=final_url,
            now=now,
            mind=resolved_mind,
        )

    def list_docs(self, iid: int, limit: int = 20) -> list[dict[str, Any]]:
        """Вернуть список усвоенных документов инстанса (свежие сверху)."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM ingested_docs WHERE instance_id=? ORDER BY ts DESC, id DESC LIMIT ?",
            iid, lim,
        )
        return [self._enrich_doc_row(r) for r in rows]

    def delete(self, iid: int, doc_id: int) -> bool:
        """Удалить запись об усвоенном документе инстанса."""
        cur = self.store.db.execute(
            "DELETE FROM ingested_docs WHERE id=? AND instance_id=?",
            (int(doc_id), iid),
        )
        return cur.rowcount > 0
