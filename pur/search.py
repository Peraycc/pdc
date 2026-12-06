"""Поиск в интернете без ключей: DuckDuckGo + Википедия параллельно, 24ч кэш и EN-фоллбек."""
import asyncio
import hashlib
import html
import logging
import re
import time

import httpx

log = logging.getLogger("search")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PUR-companion/2.0"}
WIKI_API = "https://ru.wikipedia.org/w/api.php"
EN_WIKI_API = "https://en.wikipedia.org/w/api.php"
CACHE_TTL = 24 * 3600
SPARSE_THRESHOLD = 80


def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _norm_query(query: str) -> str:
    return " ".join((query or "").strip().lower().split())


def _query_hash(norm_query: str) -> str:
    return hashlib.sha256(norm_query.encode("utf-8")).hexdigest()


class Search:
    def __init__(self, store=None, clock=None):
        self.store = store
        self.clock = clock
        self.client = httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True)

    def _now(self) -> float:
        return self.clock.time() if self.clock is not None else time.time()

    async def find(self, query) -> str:
        q = (query or "").strip()
        if not q:
            return ""
        now = self._now()
        norm = _norm_query(q)
        qh = _query_hash(norm)
        if self.store is not None:
            try:
                row = self.store.one(
                    "SELECT result, ts FROM search_cache WHERE query_hash=? AND ts>=?",
                    qh, now - CACHE_TTL,
                )
                if row and row["result"]:
                    log.info("поиск «%s» (из кэша): %d символов", q, len(row["result"]))
                    return row["result"][:3000]
            except Exception as e:
                log.warning("чтение кэша поиска не удалось: %s", e)

        results = await asyncio.gather(
            self._safe("ddg", self._ddg(q)),
            self._safe("wiki", self._wiki(q, WIKI_API, "Википедия")),
        )
        text = "\n".join(r for r in results if r).strip()
        if len(text) < SPARSE_THRESHOLD:
            en_wiki = await self._safe("wiki_en", self._wiki(q, EN_WIKI_API, "Wikipedia"))
            if en_wiki:
                text = "\n".join(p for p in (text, en_wiki) if p).strip()
        text = text[:3000]
        if text and self.store is not None:
            try:
                self.store.run("DELETE FROM search_cache WHERE ts<?", now - CACHE_TTL)
                self.store.run(
                    "INSERT OR REPLACE INTO search_cache(query_hash, query, result, ts) VALUES(?,?,?,?)",
                    qh, norm, text, now,
                )
            except Exception as e:
                log.warning("запись кэша поиска не удалась: %s", e)
        log.info("поиск «%s»: %d символов", q, len(text))
        return text

    async def _safe(self, name, coro):
        try:
            return await coro
        except Exception as e:
            log.warning("поиск %s не удался: %s", name, e)
            return ""

    async def _ddg(self, query, limit=5):
        r = await self.client.post(
            "https://html.duckduckgo.com/html/", data={"q": query, "kl": "ru-ru"}
        )
        if r.status_code != 200:
            log.warning("ddg вернул %s", r.status_code)
            return ""
        return self.parse_ddg(r.text, limit)

    @staticmethod
    def parse_ddg(page, limit=5):
        titles = re.findall(r'class="result__a"[^>]*>(.*?)</a>', page, re.S)
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div|td)>', page, re.S)
        out = []
        for t, s in zip(titles, snippets):
            t, s = _clean(t), _clean(s)
            if s:
                out.append(f"- {t}: {s}")
            if len(out) >= limit:
                break
        return "\n".join(out)

    async def _wiki(self, query, api=WIKI_API, label="Википедия"):
        # сниппеты поиска содержат текст вокруг совпадения — для дат это самое полезное
        r = await self.client.get(api, params={
            "action": "query", "list": "search", "srsearch": query,
            "format": "json", "srlimit": 5,
        })
        if r.status_code != 200:
            log.warning("wiki (%s) вернула %s", label, r.status_code)
            return ""
        hits = (r.json().get("query") or {}).get("search") or []
        if not hits:
            return ""
        out = [f"- {label}, {h['title']}: {_clean(h.get('snippet', ''))}" for h in hits]
        # плюс вступление самой подходящей статьи
        r = await self.client.get(api, params={
            "action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
            "exchars": 600, "titles": hits[0]["title"], "format": "json",
        })
        if r.status_code == 200:
            pages = (r.json().get("query") or {}).get("pages") or {}
            for p in pages.values():
                if p.get("extract"):
                    out.append(f"- {label}, {p['title']} (начало статьи): {p['extract']}")
        return "\n".join(out)

    async def close(self):
        await self.client.aclose()
