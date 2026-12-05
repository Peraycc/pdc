"""Поиск в интернете без ключей: DuckDuckGo + Википедия параллельно, результаты объединяются."""
import asyncio
import html
import logging
import re

import httpx

log = logging.getLogger("search")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PUR-companion/2.0"}
WIKI_API = "https://ru.wikipedia.org/w/api.php"


def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


class Search:
    def __init__(self):
        self.client = httpx.AsyncClient(timeout=15, headers=UA, follow_redirects=True)

    async def find(self, query) -> str:
        results = await asyncio.gather(
            self._safe("ddg", self._ddg(query)),
            self._safe("wiki", self._wiki(query)),
        )
        text = "\n".join(r for r in results if r)
        log.info("поиск «%s»: %d символов", query, len(text))
        return text[:3000]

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

    async def _wiki(self, query):
        # сниппеты поиска содержат текст вокруг совпадения — для дат это самое полезное
        r = await self.client.get(WIKI_API, params={
            "action": "query", "list": "search", "srsearch": query,
            "format": "json", "srlimit": 5,
        })
        hits = r.json()["query"]["search"]
        if not hits:
            return ""
        out = [f"- Википедия, {h['title']}: {_clean(h['snippet'])}" for h in hits]
        # плюс вступление самой подходящей статьи
        r = await self.client.get(WIKI_API, params={
            "action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
            "exchars": 600, "titles": hits[0]["title"], "format": "json",
        })
        for p in r.json()["query"]["pages"].values():
            if p.get("extract"):
                out.append(f"- Википедия, {p['title']} (начало статьи): {p['extract']}")
        return "\n".join(out)
