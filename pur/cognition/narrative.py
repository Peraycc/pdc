"""NarrativeIdentity: автобиографические главы жизни и динамические интересы Пур.

Объединяет две таблицы из `006_advanced_cognition.sql`:
- `interests`: устойчивые и меняющиеся со временем интересы (`touch_interest`, `decay_interests`
  для нетронутых > 3 дней, `top_interests`);
- `life_chapters`: периодическое сведение опыта (дневник `day` + `episode`, завершённые цели,
  активные убеждения, топ интересов и среднее настроение) в цельную главу жизни раз в
  `AGI_CHAPTER_DAYS` дней через `smart`-LLM с валидацией русского языка и отказа (`is_refusal`).
"""
from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

from .. import config, prompts
from ..memory import is_refusal, russian
from ..repeats import norm as norm_text
from ..textutil import day_label, parse_json
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.narrative")

WEIGHT_MIN = 0.05
WEIGHT_MAX = 1.0
INTEREST_BASE_WEIGHT = 0.40
INTEREST_GRACE_SEC = 3.0 * 86400.0
INTEREST_DAILY_DECAY = 0.90
ORIGIN_RE = re.compile(r"[^a-z0-9_-]")

_FALLBACK_CHAPTER_SYS = (
    "[CHAPTER_CONSOLIDATE] Ты модуль автобиографической памяти цифрового персонажа. "
    "Возвращай строго валидный JSON-объект по схеме на русском языке, без комментариев."
)

_FALLBACK_CHAPTER = """[CHAPTER_CONSOLIDATE] Сведение автобиографической главы персонажа {name} за период {period}.
ЛИЧНЫЕ ЗАПИСИ: {diary}
ЦЕЛИ: {goals}
УБЕЖДЕНИЯ: {beliefs}
ИНТЕРЕСЫ: {interests}
Верни строго один JSON-объект:
{{"title": "...", "summary": "...", "themes": [], "growth_notes": "..."}}"""


def _clamp(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def _clean_text(text: str | None, limit: int = 300) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _norm_topic(topic: str | None) -> str:
    n = norm_text(topic or "")
    if n:
        return n[:120]
    return " ".join(str(topic or "").strip().lower().replace("ё", "е").split())[:120]


def _clean_origin(origin: str | None) -> str:
    s = ORIGIN_RE.sub("", str(origin or "chat").strip().lower())[:32]
    return s or "chat"


def _parse_themes(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else [raw]
        except ValueError:
            items = [raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        c = _clean_text(str(it or ""), 80)
        nk = _norm_topic(c)
        if c and nk and nk not in seen and not is_refusal(c):
            seen.add(nk)
            out.append(c)
        if len(out) >= 5:
            break
    return out


class NarrativeIdentity:
    """Динамические интересы и автобиографические главы Пур."""

    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock
        self._last_interest_decay: dict[int, float] = {}

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _chapter_days(self) -> int:
        raw = self.store.setting("agi.chapter_days") if self.store is not None else None
        if raw is None:
            raw = getattr(config, "AGI_CHAPTER_DAYS", 7)
        try:
            return max(1, int(float(raw)))
        except (TypeError, ValueError):
            return 7

    # ---------- динамические интересы ----------
    def touch_interest(
        self,
        iid: int,
        topic: str,
        delta: float = 0.12,
        origin: str = "chat",
        now: float | None = None,
    ) -> int:
        """Создать или усилить/ослабить интерес по нормализованной теме (weight в [0.05, 1.0])."""
        clean = _clean_text(topic, 120)
        nt = _norm_topic(clean)
        if not clean or not nt:
            return 0
        t = self._now(now)
        orig = _clean_origin(origin)
        d = _clamp(delta, -1.0, 1.0, 0.12)

        existing = self.store.one(
            "SELECT * FROM interests WHERE instance_id=? AND norm_topic=?",
            iid, nt,
        )
        if existing is not None:
            old_w = _clamp(existing.get("weight"), WEIGHT_MIN, WEIGHT_MAX, 0.5)
            new_w = round(_clamp(old_w + d, WEIGHT_MIN, WEIGHT_MAX, old_w), 4)
            final_topic = clean if len(clean) >= len(existing.get("topic") or "") else existing["topic"]
            self.store.run(
                "UPDATE interests SET topic=?, weight=?, last_engaged=? WHERE id=? AND instance_id=?",
                final_topic, new_w, t, existing["id"], iid,
            )
            return int(existing["id"])

        init_w = round(_clamp(INTEREST_BASE_WEIGHT + d, WEIGHT_MIN, WEIGHT_MAX, 0.5), 4)
        rid = self.store.run(
            "INSERT INTO interests("
            "instance_id, topic, norm_topic, weight, origin, last_engaged, created"
            ") VALUES(?,?,?,?,?,?,?)",
            iid, clean, nt, init_w, orig, t, t,
        )
        return int(rid)

    def _effective_interest_weight(self, row: dict[str, Any], t: float) -> float:
        w = _clamp(row.get("weight"), WEIGHT_MIN, WEIGHT_MAX, 0.5)
        last = float(row.get("last_engaged") or row.get("created") or 0.0)
        if last <= 0.0:
            return round(w, 4)
        grace_end = last + INTEREST_GRACE_SEC
        if t <= grace_end:
            return round(w, 4)
        span_days = (t - grace_end) / 86400.0
        decayed = w * (INTEREST_DAILY_DECAY ** span_days)
        return round(_clamp(decayed, WEIGHT_MIN, WEIGHT_MAX, w), 4)

    def decay_interests(self, iid: int, now: float | None = None) -> int:
        """Плавное затухание интересов, не трогавшихся > 3 дней (идемпотентно по времени)."""
        t = self._now(now)
        rows = self.store.all("SELECT * FROM interests WHERE instance_id=?", iid)
        if not rows:
            return 0

        prev_decay = self._last_interest_decay.get(iid, 0.0)
        updated = 0
        for r in rows:
            rid = int(r["id"])
            old_w = _clamp(r.get("weight"), WEIGHT_MIN, WEIGHT_MAX, 0.5)
            if old_w <= WEIGHT_MIN:
                continue
            last = float(r.get("last_engaged") or r.get("created") or 0.0)
            if last <= 0.0:
                continue
            grace_end = last + INTEREST_GRACE_SEC
            if t <= grace_end:
                continue
            eff_from = max(grace_end, prev_decay)
            if t <= eff_from:
                continue

            span_days = (t - eff_from) / 86400.0
            new_w = round(_clamp(old_w * (INTEREST_DAILY_DECAY ** span_days), WEIGHT_MIN, WEIGHT_MAX, old_w), 4)
            if new_w < old_w - 1e-5:
                self.store.run(
                    "UPDATE interests SET weight=? WHERE id=? AND instance_id=?",
                    new_w, rid, iid,
                )
                updated += 1

        self._last_interest_decay[iid] = max(prev_decay, t)
        return updated

    def top_interests(
        self,
        iid: int,
        limit: int = 8,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Вернуть топ активных интересов инстанса."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        t = self._now(now)
        rows = self.store.all(
            "SELECT * FROM interests WHERE instance_id=? ORDER BY weight DESC, last_engaged DESC, id DESC LIMIT ?",
            iid, lim,
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["effective_weight"] = self._effective_interest_weight(r, t)
            out.append(item)
        return out

    # ---------- автобиографические главы ----------
    def _enrich_chapter(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["themes"] = _parse_themes(d.get("themes"))
        d["mood_avg"] = round(_clamp(d.get("mood_avg"), -1.0, 1.0, 0.0), 4)
        return d

    def list_chapters(self, iid: int, limit: int = 12) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM life_chapters WHERE instance_id=? "
            "ORDER BY COALESCE(period_end, created) DESC, id DESC LIMIT ?",
            iid, lim,
        )
        return [self._enrich_chapter(r) for r in rows]

    def chapters(self, iid: int, limit: int = 5) -> list[dict[str, Any]]:
        """Алиас `list_chapters` для соответствия `NarrativeIdentityProto`."""
        return self.list_chapters(iid, limit=limit)

    def _estimate_mood_avg(self, iid: int, mind: Any, period_start: float, period_end: float) -> float:
        vals: list[float] = []
        try:
            diag_rows = self.store.all(
                "SELECT avg_mood_v FROM diagnostics_log WHERE instance_id=? AND ts>=? AND ts<=?",
                iid, period_start, period_end,
            )
            for r in diag_rows:
                v = r.get("avg_mood_v")
                if v is not None and not isinstance(v, bool):
                    fv = float(v)
                    if math.isfinite(fv):
                        vals.append(max(-1.0, min(1.0, fv)))
        except Exception:
            pass

        sim = getattr(mind, "sim", None) if mind is not None else None
        if sim is not None:
            try:
                st = sim.get(iid)
                mv = (st.get("mood") or {}).get("v") if isinstance(st, dict) else None
                if mv is not None and not isinstance(mv, bool):
                    fmv = float(mv)
                    if math.isfinite(fmv):
                        vals.append(max(-1.0, min(1.0, fmv)))
            except Exception:
                pass

        if not vals:
            return 0.0
        return round(max(-1.0, min(1.0, sum(vals) / len(vals))), 4)

    async def consolidate_chapter(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Свести прошедший период в новую автобиографическую главу в `life_chapters`."""
        t = self._now(now)
        chapter_days = self._chapter_days()

        latest = self.store.one(
            "SELECT period_end, created FROM life_chapters WHERE instance_id=? "
            "ORDER BY COALESCE(period_end, created) DESC, id DESC LIMIT 1",
            iid,
        )
        last_end = float(latest["period_end"] or latest["created"] or 0.0) if latest else 0.0

        if not force:
            if not is_agi_enabled(self.store, "agi.narrative"):
                return None
            if latest is not None and (t - last_end) < chapter_days * 86400.0:
                return None

        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is None or not callable(getattr(llm, "chat", None)):
            return None

        period_start = last_end if (latest is not None and last_end > 0.0 and last_end < t) else (t - chapter_days * 86400.0)
        period_end = t

        diary_rows = self.store.all(
            "SELECT kind, day, text, ts FROM diary "
            "WHERE instance_id=? AND kind IN ('day', 'episode') AND ts>=? AND ts<=? "
            "ORDER BY ts ASC LIMIT 24",
            iid, period_start, period_end,
        )
        if not diary_rows and force:
            diary_rows = self.store.all(
                "SELECT kind, day, text, ts FROM diary "
                "WHERE instance_id=? AND kind IN ('day', 'episode') "
                "ORDER BY ts DESC LIMIT 10",
                iid,
            )
            diary_rows.reverse()

        goals_rows = self.store.all(
            "SELECT title, domain, status, progress, completed, updated FROM goals "
            "WHERE instance_id=? AND (status='done' OR status='active') "
            "ORDER BY CASE status WHEN 'done' THEN 0 ELSE 1 END, COALESCE(completed, updated) DESC LIMIT 10",
            iid,
        )
        beliefs_rows = self.store.all(
            "SELECT domain, rule, confidence FROM beliefs "
            "WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
            "ORDER BY confidence DESC, updated DESC LIMIT 10",
            iid,
        )
        interests_rows = self.top_interests(iid, limit=8, now=t)

        if not force and not (diary_rows or goals_rows or beliefs_rows or interests_rows):
            return None

        diary_txt = "\n".join(
            f"- [{r['kind']}{' ' + r['day'] if r.get('day') else ''}] {_clean_text(r['text'], 240)}"
            for r in diary_rows
        ) or "(записей за период нет)"

        goals_txt = "\n".join(
            f"- [{g['status']}] {g['title']} ({g['domain']}, {int(round(float(g.get('progress') or 0.0) * 100))}%)"
            for g in goals_rows
        ) or "(нет)"

        beliefs_txt = "\n".join(
            f"- [{b['domain']}] {b['rule']}"
            for b in beliefs_rows
        ) or "(нет)"

        interests_txt = "\n".join(
            f"- {it['topic']} (вес {float(it['weight']):.2f})"
            for it in interests_rows
        ) or "(нет)"

        try:
            p_start_lbl = day_label(self.clock.local(period_start))
            p_end_lbl = day_label(self.clock.local(period_end))
            period_lbl = f"{p_start_lbl} — {p_end_lbl}"
        except Exception:
            period_lbl = f"{chapter_days} дн."

        char = getattr(mind, "char", None)
        char_name = char.name if char is not None else "Пур"
        sys_prompt = getattr(prompts, "CHAPTER_SYS", _FALLBACK_CHAPTER_SYS)
        user_tpl = getattr(prompts, "CHAPTER", _FALLBACK_CHAPTER)
        user_prompt = user_tpl.format(
            name=char_name,
            period=period_lbl,
            diary=diary_txt,
            goals=goals_txt,
            beliefs=beliefs_txt,
            interests=interests_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                max_tokens=600,
                temperature=0.45,
                json_mode=True,
            )
        except Exception as e:
            log.warning("консолидация главы #%s: сбой модели: %s", iid, str(e)[:160])
            return None

        data = parse_json(raw)
        if not isinstance(data, dict) or not data:
            return None

        title = _clean_text(data.get("title") or "", 140)
        summary = _clean_text(data.get("summary") or "", 800)
        growth = _clean_text(data.get("growth_notes") or "", 400)
        if growth and is_refusal(growth):
            growth = ""

        if len(title) < 3 or len(summary) < 12:
            return None
        if is_refusal(title) or is_refusal(summary):
            return None
        if not russian(f"{title} {summary}", min_share=0.5):
            return None

        themes = _parse_themes(data.get("themes"))
        mood_avg = self._estimate_mood_avg(iid, mind, period_start, period_end)

        cid = self.store.run(
            "INSERT INTO life_chapters("
            "instance_id, title, summary, period_start, period_end, themes, growth_notes, mood_avg, created"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            iid,
            title,
            summary,
            period_start,
            period_end,
            json.dumps(themes, ensure_ascii=False),
            growth,
            mood_avg,
            t,
        )

        row = self.store.one("SELECT * FROM life_chapters WHERE id=? AND instance_id=?", cid, iid)
        return self._enrich_chapter(row) if row else {
            "id": int(cid),
            "instance_id": int(iid),
            "title": title,
            "summary": summary,
            "period_start": period_start,
            "period_end": period_end,
            "themes": themes,
            "growth_notes": growth,
            "mood_avg": mood_avg,
            "created": t,
        }

    async def maybe_consolidate_chapter(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Алиас `consolidate_chapter` для соответствия `NarrativeIdentityProto`."""
        return await self.consolidate_chapter(iid, mind, now=now, force=force)

    def render_prompt(
        self,
        iid: int,
        now: float | None = None,
        max_chars: int = 300,
    ) -> str:
        """Компактный блок: последняя глава жизни + топ активных интересов."""
        # Поддержка вызова render_prompt(iid, 300) без именованного max_chars:
        if isinstance(now, int) and not isinstance(now, bool) and now <= 5000:
            max_chars = now
            now = None
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""

        t = self._now(now)
        chaps = self.list_chapters(iid, limit=1)
        ints = [
            it for it in self.top_interests(iid, limit=6, now=t)
            if float(it.get("effective_weight", it.get("weight", 0.0))) >= 0.20
        ]
        if not chaps and not ints:
            return ""

        header = "ТВОЯ НИТЬ ЖИЗНИ И ИНТЕРЕСЫ:"
        lines = [header]
        used = len(header)

        if chaps:
            ch = chaps[0]
            chap_body = f"- глава «{ch['title'][:55]}»: {ch['summary'][:120]}"
            if used + 1 + len(chap_body) <= budget:
                lines.append(chap_body)
                used += 1 + len(chap_body)
            else:
                avail = budget - used - 1
                if avail >= 28:
                    lines.append(chap_body[: avail - 1].rstrip() + "…")
                    used = budget

        if ints and used + 24 <= budget:
            topics = [it["topic"][:35] for it in ints[:5]]
            int_line = "- сейчас тянет к: " + ", ".join(topics)
            if used + 1 + len(int_line) <= budget:
                lines.append(int_line)
                used += 1 + len(int_line)
            else:
                avail = budget - used - 1
                if avail >= 22:
                    lines.append(int_line[: avail - 1].rstrip(" ,") + "…")

        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.") + "…"
        return text

    def delete_interest(self, iid: int, interest_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM interests WHERE id=? AND instance_id=?",
            (interest_id, iid),
        )
        return cur.rowcount > 0

    def delete_chapter(self, iid: int, chapter_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM life_chapters WHERE id=? AND instance_id=?",
            (chapter_id, iid),
        )
        return cur.rowcount > 0
