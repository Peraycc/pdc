"""Проверка её жизни на противоречия: журнал, день, переписка — по правилам и (по желанию) моделью.

Правила (без модели, дёшево — можно гонять хоть каждый час):
- занятия не накладываются, в жизни нет дыр (дыра = ядро не работало);
- каждую ночь она спит, и спит ночью;
- она не пишет во сне (кроме тревожных сообщений) и из мест без связи;
- события в лесу и у озера — только когда она там;
- одно и то же значимое событие не повторяется за день;
- на сообщения отвечает, обещания выполняет, дневник ведёт;
- не повторяется (детектор повторов на её сообщениях), не пишет первой слишком часто.

Модель (judge): сверяет её сообщения с тем, что в тот момент было в её жизни, — «сказала, что в лесу,
а была дома», «рассказала про серию, которую не смотрела».
"""
import json
import logging
import math
import re
from datetime import timedelta

from .cognition.contracts import get_mind_config
from .mind import URGENT_RE
from .repeats import Repeats, norm as norm_text
from .textutil import day_label, human_gap, parse_json

log = logging.getLogger("audit")
OUTDOOR = {"fields", "forest", "lake"}
LEVELS = ("ошибка", "противоречие", "странно", "заметка")

JUDGE = """Ты проверяешь цифрового персонажа {name} на противоречия. У неё есть своя жизнь: журнал занятий и событий — это правда. Ниже её сообщения собеседнику, и для каждого — что с ней было в тот момент по журналу, а также её активные цели и недавние внутренние мысли.

{items}

Найди сообщения, где она противоречит журналу: говорит, что делает или делала не то, что было; что она не там, где была; рассказывает о событии, которого не было в журнале, как о случившемся сегодня; путает время суток. Мелкие придуманные подробности, чувства, мнения и шутки — не противоречие. Если она в сообщении упоминает мелочь, которой нет в журнале, но которая не спорит с ним, — тоже не противоречие.
Внутренние мысли и планы («думаю/хочу сделать X», активные цели) — это НЕ противоречие, если она подаёт их именно как планы, намерения или размышления; противоречие — только если она выдаёт невыполненный план или мысль за уже свершившийся факт прошлого.

Ответ — только JSON: {{"issues": [{{"n": номер сообщения, "why": "что именно не сходится, одной фразой"}}]}}. Нет противоречий — пустой список."""


def finding(level, rule, ts, text):
    return {"level": level, "rule": rule, "ts": ts, "text": text}


class Audit:
    def __init__(self, mind):
        self.mind = mind
        self.store, self.clock = mind.store, mind.clock

    # ---------- её день ----------
    def timeline(self, iid, until):
        sim = self.mind.sim
        st = sim.get(iid)
        tl = [list(x) + [[]] * (6 - len(x)) for x in st.get("timeline", [])]
        act = st.get("act")
        if act:
            tl.append([act["start"], min(until, act["end"]), act["id"], act.get("name", act["id"]), act.get("place"),
                       [[p, s, e] for p, s, e in act.get("route", [])]])
        return sorted(tl, key=lambda x: x[0])

    @staticmethod
    def at(tl, ts):
        """(запись дня, место) в момент ts."""
        for x in tl:
            if x[0] <= ts < x[1] + 1:
                for p, s, e in x[5] or []:
                    if s <= ts < e:
                        return x, p
                return x, (x[4] if x[4] not in OUTDOOR or not x[5] else "house")
        return None, None

    def ev_line(self, e):
        return f"{self.clock.local(e['ts']):%H:%M} {e['text']}"

    def place_name(self, pid):
        return ((self.mind.world["world"].get("places") or {}).get(pid) or {}).get("name", pid or "?")

    def _has_table(self, name):
        return bool(self.store.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", name))

    # ---------- правила ----------
    def run(self, iid=None, since=None, until=None):
        mind = self.mind
        iid = iid or mind.owner_instance()
        until = until or self.clock.time()
        since = since or until - 7 * 86400
        out, stats = [], {}
        if not iid or not mind.sim:
            return {"findings": [], "stats": {}, "from": since, "to": until}
        mind.sim.step(iid)
        tl = [x for x in self.timeline(iid, until) if x[1] > since and x[0] < until]
        if tl:
            since = max(since, tl[0][0])
        sim = mind.sim
        loc = self.clock.local

        # 1. непрерывность дня
        gaps = []
        for a, b in zip(tl, tl[1:]):
            if b[0] < a[1] - 60:
                out.append(finding("ошибка", "накладываются", b[0], f"занятия накладываются: «{a[3]}» до {loc(a[1]):%H:%M} "
                                                                    f"и «{b[3]}» с {loc(b[0]):%H:%M}"))
            elif b[0] - a[1] > 30 * 60:
                gaps.append((a[1], b[0]))
                out.append(finding("заметка", "пробел", a[1], f"пробел в её жизни {human_gap(b[0] - a[1])} — "
                                                              "ядро не работало, жизнь продолжилась без подробностей"))
        if tl and until - tl[-1][1] > 30 * 60:
            gaps.append((tl[-1][1], until))

        # 2. сон каждую ночь
        sleeps = [x for x in tl if x[2] == "sleep"]
        d = loc(since).replace(hour=23, minute=0, second=0, microsecond=0)
        if loc(since).hour >= 23:
            d += timedelta(days=1)
        nights = 0
        while (d + timedelta(hours=12)).timestamp() <= until:
            a, b = d.timestamp(), (d + timedelta(hours=12)).timestamp()
            offline = sum(max(0, min(b, g1) - max(a, g0)) for g0, g1 in gaps)
            if offline > 4 * 3600:
                d += timedelta(days=1)
                continue
            slept = sum(max(0, min(b, x[1]) - max(a, x[0])) for x in sleeps)
            nights += 1
            if slept < 3 * 3600:
                out.append(finding("ошибка", "без сна", a, f"в ночь на {day_label(d + timedelta(days=1))} почти не спала "
                                                           f"({human_gap(slept)})"))
            d += timedelta(days=1)
        for x in sleeps:
            if x[0] <= since + 60:
                continue  # сон обрезан началом проверки
            if x[1] - x[0] < 3.5 * 3600 and x[1] < until - 60:
                out.append(finding("странно", "короткий сон", x[0], f"спала всего {human_gap(x[1] - x[0])} "
                                                                    f"({loc(x[0]):%H:%M}–{loc(x[1]):%H:%M})"))
            h = loc(x[0]).hour + loc(x[0]).minute / 60
            if 4 <= h < 21.5:
                out.append(finding("странно", "сон днём", x[0], f"легла спать в {loc(x[0]):%H:%M}"))
        stats["nights"] = nights

        # 3. переписка: во сне и без связи не пишет
        convs = self.store.all("SELECT id, kind FROM convs WHERE instance_id=?", iid)
        cids = [c["id"] for c in convs]
        msgs = self.store.all(f"SELECT id, conv_id, role, content, ts FROM messages WHERE conv_id IN ({','.join('?' * len(cids))}) "
                              "AND ts>=? AND ts<=? ORDER BY id", *cids, since, until) if cids else []
        mine = [m for m in msgs if m["role"] == "assistant"]
        for m in mine:
            x, place = self.at(tl, m["ts"])
            if not x:
                continue
            prev = [u for u in msgs if u["conv_id"] == m["conv_id"] and u["role"] == "user"
                    and m["ts"] - 20 * 60 <= u["ts"] <= m["ts"]]
            if x[2] == "sleep" and not any(URGENT_RE.search(u["content"]) for u in prev):
                out.append(finding("странно", "пишет во сне", m["ts"], f"написала во сне: «{m['content'][:70]}» "
                                                                       "(если её не будили /nudge)"))
            if sim.signal(place) == "none":
                out.append(finding("ошибка", "без связи", m["ts"], f"написала из места без связи ({self.place_name(place)}): "
                                                                   f"«{m['content'][:70]}»"))

        # 4. события там, где она была
        events = self.store.all("SELECT id, ts, kind, place, text, data, significance, source FROM events WHERE instance_id=? "
                                "AND ts>=? AND ts<=? ORDER BY ts", iid, since, until)
        for e in events:
            if e["source"] != "sim" or not e["place"]:
                continue
            x, place = self.at(tl, e["ts"])
            if x and e["place"] in OUTDOOR and place not in OUTDOOR:
                out.append(finding("ошибка", "событие не там", e["ts"],
                                   f"«{e['text'][:70]}» — {self.place_name(e['place'])}, а она была: {self.place_name(place)}"))
            if x and x[2] == "sleep" and e["kind"] not in ("parcel", "news_item", "weather", "story"):
                out.append(finding("странно", "событие во сне", e["ts"], f"во сне: «{e['text'][:70]}»"))
        seen = {}
        for e in events:
            if e["source"] == "sim" and e["significance"] >= 3 and '"media"' not in (e["data"] or ""):  # два трудных места в игре за вечер — бывает
                key = (loc(e["ts"]).date(), e["text"])
                if key in seen:
                    out.append(finding("странно", "дважды", e["ts"], f"дважды за день: «{e['text'][:70]}»"))
                seen[key] = e

        # 5. ответы, обещания, дневник
        dms = {c["id"] for c in convs if c["kind"] == "dm"}
        delays = []
        for u in msgs:
            if u["role"] != "user" or u["conv_id"] not in dms:
                continue
            after = next((m for m in msgs if m["conv_id"] == u["conv_id"] and m["id"] > u["id"]), None)
            if after and after["role"] == "user":
                continue  # он написал дальше — отвечают на последнее
            if len(u["content"].split()) <= 2 and not u["content"].endswith("?"):
                continue  # на «понятно», «хаха» хватает реакции, а реакции в переписку не пишутся
            nxt = next((m for m in mine if m["conv_id"] == u["conv_id"] and m["id"] > u["id"]), None)
            if nxt:
                delays.append(nxt["ts"] - u["ts"])
            if nxt is None and until - u["ts"] > 12 * 3600:
                later = self.store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND id>?", u["conv_id"], u["id"])
                if not later:
                    out.append(finding("ошибка", "не ответила", u["ts"], f"не ответила на «{u['content'][:60]}» "
                                                                       f"уже {human_gap(until - u['ts'])}"))
            elif nxt and nxt["ts"] - u["ts"] > 14 * 3600:
                out.append(finding("странно", "долго молчала", u["ts"], f"ответила через {human_gap(nxt['ts'] - u['ts'])} "
                                                                       f"на «{u['content'][:50]}»"))
        for t in self.store.all("SELECT * FROM tasks WHERE instance_id=? AND status='open' AND kind='promise' AND due<?",
                                iid, until - 3600):
            out.append(finding("ошибка", "обещание", t["due"], f"обещала и не сделала: «{t['text'][:70]}»"))
        days_talk = {}
        for m in msgs:
            days_talk[loc(m["ts"]).strftime("%d.%m")] = days_talk.get(loc(m["ts"]).strftime("%d.%m"), 0) + 1
        diary = [r["ts"] for r in self.store.all("SELECT ts FROM diary WHERE instance_id=? AND kind='day'", iid)]
        for x in sleeps:
            day = loc(x[0] - 6 * 3600).strftime("%d.%m")  # легла после полуночи — это ещё вчерашний день
            wrote = any(x[0] - 3600 <= t <= x[0] + 4 * 3600 for t in diary)
            if x[0] < until - 4 * 3600 and x[0] > since + 3600 and days_talk.get(day, 0) >= 3 and not wrote:
                out.append(finding("странно", "без дневника", x[0], f"за {day} нет записи в дневнике"))

        # 6. повторы и инициатива
        R = Repeats(mind.char.get("repeats"))
        rep_n = 0
        firsts = {}
        for cid in cids:
            conv_msgs = [m for m in msgs if m["conv_id"] == cid]
            hers = []
            prev = None
            for m in conv_msgs:
                if m["role"] == "assistant":
                    if R.issues(m["content"], hers):
                        rep_n += 1
                    hers.append(m["content"])
                    if cid in dms and prev is not None and prev["role"] == "assistant" and m["ts"] - prev["ts"] > 3600:
                        k = loc(m["ts"]).strftime("%d.%m")  # написала первой: перед этим — её же сообщение час назад
                        firsts[k] = firsts.get(k, 0) + 1
                prev = m
        if mine and rep_n / len(mine) > 0.15:
            out.append(finding("странно", "повторы", until, f"повторяется: {rep_n} из {len(mine)} её сообщений с повтором"))
        for k, n in firsts.items():
            if n > 4:
                out.append(finding("странно", "навязчиво", until, f"{k} писала первой {n} раз"))

        # 7. её состояние
        st = sim.get(iid)
        for kind, m in (st.get("media") or {}).items():
            if isinstance(m, dict) and m.get("total") and (m.get("ep") or 0) > m["total"]:
                out.append(finding("ошибка", "медиа", until, f"{kind} «{m.get('title')}»: серия {m['ep']} из {m['total']}"))

        # 8. когниция: мысли во сне, перегрев мыслей, зависшие цели, структурные инварианты убеждений
        bg_count = 0
        active_goals_count = 0
        active_beliefs_count = 0
        if self._has_table("thoughts"):
            bg_thoughts = self.store.all(
                "SELECT id, ts, trigger, text FROM thoughts WHERE instance_id=? AND kind='bg' "
                "AND ts>=? AND ts<=? ORDER BY ts ASC, id ASC",
                iid, since, until,
            )
            bg_count = len(bg_thoughts)
            for th in bg_thoughts:
                x, _ = self.at(tl, th["ts"])
                if x and x[2] == "sleep":
                    out.append(finding("странно", "мысли во сне", th["ts"],
                                       f"фоновая мысль во сне: «{str(th.get('text') or '')[:70]}»"))
            max_per_hour = get_mind_config(self.store)["agi.max_thoughts_hour"]
            peak_n, peak_ts = 0, until
            left = 0
            for right, th in enumerate(bg_thoughts):
                while bg_thoughts[left]["ts"] <= th["ts"] - 3600.0:
                    left += 1
                win_n = right - left + 1
                if win_n > peak_n:
                    peak_n = win_n
                    peak_ts = th["ts"]
            if peak_n > max_per_hour:
                out.append(finding("ошибка", "перегрев мыслей", peak_ts,
                                   f"перегрев фоновых мыслей: {peak_n} за час при лимите {max_per_hour}"))
            if len(bg_thoughts) >= 5:
                RT = Repeats({"window": 12, "near": 0.5, "gimmicks": []})
                th_seen, th_dups = [], 0
                for th in bg_thoughts:
                    txt = str(th.get("text") or "").strip()
                    if th_seen and RT.is_dup(RT.issues(txt, th_seen)):
                        th_dups += 1
                    th_seen.append(txt)
                if th_dups / len(bg_thoughts) >= 0.40:
                    out.append(finding(
                        "странно", "перегрев мыслей", bg_thoughts[-1]["ts"],
                        f"однообразные фоновые мысли: {th_dups} из {len(bg_thoughts)} "
                        f"({round(100 * th_dups / len(bg_thoughts))}%)",
                    ))

        if self._has_table("goals"):
            active_goals = self.store.all(
                "SELECT id, title, updated, created FROM goals WHERE instance_id=? AND status='active' ORDER BY updated ASC",
                iid,
            )
            active_goals_count = len(active_goals)
            if active_goals_count > 5:
                out.append(finding("странно", "зависшая цель", until,
                                   f"слишком много активных целей одновременно: {active_goals_count} (лимит 5)"))
            for g in active_goals:
                upd = float(g.get("updated") or g.get("created") or 0)
                if upd and until - upd > 72 * 3600:
                    out.append(finding("странно", "зависшая цель", upd,
                                       f"активная цель #{g['id']} «{str(g.get('title') or '')[:60]}» "
                                       f"без обновлений {human_gap(until - upd)}"))

        if self._has_table("beliefs"):
            beliefs_rows = self.store.all(
                "SELECT id, rule, confidence, status, replaced_by, updated, created FROM beliefs WHERE instance_id=?",
                iid,
            )
            all_b_ids = {b["id"] for b in beliefs_rows}
            seen_rules = {}
            for b in beliefs_rows:
                bts = float(b.get("updated") or b.get("created") or until)
                conf = b.get("confidence")
                bad_conf = True
                if conf is not None and not isinstance(conf, bool):
                    try:
                        cf = float(conf)
                        bad_conf = not (math.isfinite(cf) and 0.0 <= cf <= 1.0)
                    except (TypeError, ValueError):
                        bad_conf = True
                if bad_conf:
                    out.append(finding("ошибка", "убеждения", bts,
                                       f"убеждение #{b['id']}: уверенность вне [0, 1] ({conf})"))
                if b.get("status") == "active" and b.get("replaced_by") is not None:
                    out.append(finding("ошибка", "убеждения", bts,
                                       f"убеждение #{b['id']}: status='active' при replaced_by={b['replaced_by']}"))
                if b.get("replaced_by") is not None and b["replaced_by"] not in all_b_ids:
                    out.append(finding("ошибка", "убеждения", bts,
                                       f"убеждение #{b['id']}: битая ссылка replaced_by={b['replaced_by']}"))
                if b.get("status") == "active":
                    active_beliefs_count += 1
                    nr = norm_text(b.get("rule") or "")
                    if nr:
                        if nr in seen_rules:
                            out.append(finding("ошибка", "убеждения", bts,
                                               f"дубль активного убеждения #{b['id']} и #{seen_rules[nr]}: "
                                               f"«{str(b.get('rule') or '')[:60]}»"))
                        else:
                            seen_rules[nr] = b["id"]

        # 9. обучение: учебные сессии во сне, mastery понятий/навыков в [0, 1], петли в concept_links
        study_count = 0
        concepts_count = 0
        skills_count = 0
        if self._has_table("thoughts"):
            study_thoughts = self.store.all(
                "SELECT id, ts, trigger, text FROM thoughts WHERE instance_id=? AND kind='study' "
                "AND ts>=? AND ts<=? ORDER BY ts ASC, id ASC",
                iid, since, until,
            )
            study_count = len(study_thoughts)
            for th in study_thoughts:
                x, _ = self.at(tl, th["ts"])
                if x and x[2] == "sleep":
                    out.append(finding(
                        "странно", "учёба во сне", th["ts"],
                        f"учебная сессия во сне: «{str(th.get('text') or '')[:70]}»",
                    ))

        if self._has_table("concepts"):
            concept_rows = self.store.all(
                "SELECT id, name, mastery, updated, created FROM concepts WHERE instance_id=?",
                iid,
            )
            concepts_count = len(concept_rows)
            for c in concept_rows:
                cts = float(c.get("updated") or c.get("created") or until)
                m_val = c.get("mastery")
                bad_m = True
                if m_val is not None and not isinstance(m_val, bool):
                    try:
                        mf = float(m_val)
                        bad_m = not (math.isfinite(mf) and 0.0 <= mf <= 1.0)
                    except (TypeError, ValueError):
                        bad_m = True
                if bad_m:
                    out.append(finding(
                        "ошибка", "обучение", cts,
                        f"понятие #{c['id']} «{str(c.get('name') or '')[:50]}»: mastery вне [0, 1] ({m_val})",
                    ))

        if self._has_table("skills"):
            skill_rows = self.store.all(
                "SELECT id, name, mastery, status, updated, created FROM skills WHERE instance_id=?",
                iid,
            )
            skills_count = sum(1 for sk in skill_rows if sk.get("status") == "active")
            for sk in skill_rows:
                sts = float(sk.get("updated") or sk.get("created") or until)
                m_val = sk.get("mastery")
                bad_m = True
                if m_val is not None and not isinstance(m_val, bool):
                    try:
                        mf = float(m_val)
                        bad_m = not (math.isfinite(mf) and 0.0 <= mf <= 1.0)
                    except (TypeError, ValueError):
                        bad_m = True
                if bad_m:
                    out.append(finding(
                        "ошибка", "обучение", sts,
                        f"навык #{sk['id']} «{str(sk.get('name') or '')[:50]}»: mastery вне [0, 1] ({m_val})",
                    ))

        if self._has_table("concept_links"):
            self_loops = self.store.all(
                "SELECT id, src_id, dst_id, relation, created FROM concept_links "
                "WHERE instance_id=? AND src_id=dst_id",
                iid,
            )
            for ln in self_loops:
                lts = float(ln.get("created") or until)
                out.append(finding(
                    "ошибка", "обучение", lts,
                    f"петля в графе понятий (concept_links #{ln['id']}: src_id==dst_id=={ln['src_id']})",
                ))

        # 10. расширенная когниция: творчество во сне, диапазоны аффекта / эпистемики / диагностики
        def _in_range(val, lo, hi):
            if val is None or isinstance(val, bool):
                return False
            try:
                fv = float(val)
                return math.isfinite(fv) and lo <= fv <= hi
            except (TypeError, ValueError):
                return False

        creative_count = 0
        affect_count = 0
        claims_count = 0
        if self._has_table("thoughts"):
            cr_thoughts = self.store.all(
                "SELECT id, ts, trigger, text FROM thoughts WHERE instance_id=? AND kind='creative' "
                "AND ts>=? AND ts<=? ORDER BY ts ASC, id ASC",
                iid, since, until,
            )
            for th in cr_thoughts:
                x, _ = self.at(tl, th["ts"])
                if x and x[2] == "sleep" and th["ts"] < x[1] - 1:
                    out.append(finding(
                        "странно", "творчество во сне", th["ts"],
                        f"творческая мысль во сне: «{str(th.get('text') or '')[:70]}»",
                    ))

        if self._has_table("creative_projects"):
            cr_rows = self.store.all(
                "SELECT id, title, updated, created, completed FROM creative_projects WHERE instance_id=?",
                iid,
            )
            creative_count = len(cr_rows)
            for pr in cr_rows:
                ts_c = float(pr.get("updated") or pr.get("created") or 0)
                if since <= ts_c <= until:
                    x, _ = self.at(tl, ts_c)
                    if x and x[2] == "sleep" and ts_c < x[1] - 1:
                        out.append(finding(
                            "странно", "творчество во сне", ts_c,
                            f"творческий проект #{pr['id']} «{str(pr.get('title') or '')[:60]}» обновлялся во сне",
                        ))

        if self._has_table("affective_tags"):
            aff_rows = self.store.all(
                "SELECT id, target_key, label, valence, arousal, updated FROM affective_tags WHERE instance_id=?",
                iid,
            )
            affect_count = len(aff_rows)
            for af in aff_rows:
                ats = float(af.get("updated") or until)
                lbl = str(af.get("label") or af.get("target_key") or "")[:40]
                if not _in_range(af.get("valence"), -1.0, 1.0):
                    out.append(finding(
                        "ошибка", "аффект и верификация", ats,
                        f"аффективный тег #{af['id']} «{lbl}»: valence вне [-1, 1] ({af.get('valence')})",
                    ))
                if not _in_range(af.get("arousal"), 0.0, 1.0):
                    out.append(finding(
                        "ошибка", "аффект и верификация", ats,
                        f"аффективный тег #{af['id']} «{lbl}»: arousal вне [0, 1] ({af.get('arousal')})",
                    ))

        if self._has_table("epistemic_claims"):
            cl_rows = self.store.all(
                "SELECT id, claim, reliability, updated, created FROM epistemic_claims WHERE instance_id=?",
                iid,
            )
            claims_count = len(cl_rows)
            for cl in cl_rows:
                cts = float(cl.get("updated") or cl.get("created") or until)
                if not _in_range(cl.get("reliability"), 0.0, 1.0):
                    out.append(finding(
                        "ошибка", "аффект и верификация", cts,
                        f"утверждение #{cl['id']} «{str(cl.get('claim') or '')[:50]}»: reliability вне [0, 1] ({cl.get('reliability')})",
                    ))

        if self._has_table("diagnostics_log"):
            dg_rows = self.store.all(
                "SELECT id, day, budget_scale, ts FROM diagnostics_log WHERE instance_id=?",
                iid,
            )
            for dg in dg_rows:
                dts = float(dg.get("ts") or until)
                if not _in_range(dg.get("budget_scale"), 0.2, 1.0):
                    out.append(finding(
                        "ошибка", "аффект и верификация", dts,
                        f"диагностика #{dg['id']} ({dg.get('day') or '?'}): budget_scale вне [0.2, 1.0] ({dg.get('budget_scale')})",
                    ))

        # 11. глубокая когниция: исследование во сне, границы параметров калибровки и уверенности ритмов
        research_count = 0
        prospective_count = 0
        cal_count = 0
        if self._has_table("research_sessions"):
            rs_rows = self.store.all(
                "SELECT id, topic, status, created FROM research_sessions WHERE instance_id=?",
                iid,
            )
            research_count = len(rs_rows)
            for rs in rs_rows:
                rts = float(rs.get("created") or 0.0)
                if since <= rts <= until:
                    x, _ = self.at(tl, rts)
                    if x and x[2] == "sleep" and rts < x[1] - 1:
                        out.append(finding(
                            "странно", "исследование во сне", rts,
                            f"исследование #{rs['id']} «{str(rs.get('topic') or '')[:60]}» начато во сне",
                        ))

        if self._has_table("style_calibration"):
            cal_bounds = {
                "verbosity": (-1.0, 1.0),
                "humor": (0.0, 1.0),
                "analogy_depth": (0.0, 1.0),
                "curiosity_rate": (0.5, 1.5),
                "directness": (0.0, 1.0),
            }
            cal_rows = self.store.all(
                "SELECT id, version, params, created FROM style_calibration WHERE instance_id=?",
                iid,
            )
            cal_count = len(cal_rows)
            for cal in cal_rows:
                cts = float(cal.get("created") or until)
                raw_p = cal.get("params")
                parsed_p = None
                if isinstance(raw_p, dict):
                    parsed_p = raw_p
                elif isinstance(raw_p, str) and raw_p.strip():
                    try:
                        parsed_p = json.loads(raw_p)
                    except ValueError:
                        parsed_p = None
                if not isinstance(parsed_p, dict):
                    out.append(finding(
                        "ошибка", "калибровка и ритмы", cts,
                        f"калибровка #{cal['id']} (v{cal.get('version', '?')}): некорректный JSON params",
                    ))
                    continue
                for pk, (lo, hi) in cal_bounds.items():
                    if pk in parsed_p and not _in_range(parsed_p.get(pk), lo, hi):
                        out.append(finding(
                            "ошибка", "калибровка и ритмы", cts,
                            f"калибровка #{cal['id']} (v{cal.get('version', '?')}): {pk} вне [{lo}, {hi}] ({parsed_p.get(pk)})",
                        ))

        if self._has_table("prospective_items"):
            pr_rows = self.store.all(
                "SELECT id, kind, title, confidence, updated, created FROM prospective_items WHERE instance_id=?",
                iid,
            )
            prospective_count = len(pr_rows)
            for pi in pr_rows:
                pts = float(pi.get("updated") or pi.get("created") or until)
                if not _in_range(pi.get("confidence"), 0.0, 1.0):
                    out.append(finding(
                        "ошибка", "калибровка и ритмы", pts,
                        f"ритм/дата #{pi['id']} «{str(pi.get('title') or '')[:50]}»: confidence вне [0, 1] ({pi.get('confidence')})",
                    ))

        acts = {}
        for x in tl:
            acts[x[2]] = acts.get(x[2], 0) + (min(x[1], until) - max(x[0], since)) / 3600
        delays.sort()
        stats.update({
            "days": round((until - since) / 86400, 1), "her_messages": len(mine),
            "his_messages": sum(1 for m in msgs if m["role"] == "user"),
            "reply_median": human_gap(delays[len(delays) // 2]) if delays else "—",
            "first_messages": sum(firsts.values()), "repeats": rep_n,
            "events": len(events), "hours": {k: round(v, 1) for k, v in sorted(acts.items(), key=lambda kv: -kv[1])[:10]},
            "sleep": [f"{loc(x[0]):%d.%m %H:%M}–{loc(x[1]):%H:%M}" for x in sleeps][-7:],
            "bg_thoughts": bg_count, "active_goals": active_goals_count, "active_beliefs": active_beliefs_count,
            "study_thoughts": study_count, "concepts": concepts_count, "active_skills": skills_count,
            "creative_projects": creative_count, "affective_tags": affect_count, "epistemic_claims": claims_count,
            "research_sessions": research_count, "prospective_items": prospective_count, "calibrations": cal_count,
        })
        out.sort(key=lambda f: (LEVELS.index(f["level"]), f["ts"]))
        return {"findings": out, "stats": stats, "from": since, "to": until}

    # ---------- проверка моделью ----------
    async def judge(self, iid=None, since=None, until=None, limit=14):
        """Её сообщения против журнала: где она говорит не то, что было."""
        mind = self.mind
        iid = iid or mind.owner_instance()
        until = until or self.clock.time()
        since = since or until - 3 * 86400
        if not iid or not mind.sim:
            return []
        tl = self.timeline(iid, until)
        cids = [c["id"] for c in self.store.all("SELECT id FROM convs WHERE instance_id=?", iid)]
        if not cids:
            return []
        rows = self.store.all(f"SELECT content, ts FROM messages WHERE conv_id IN ({','.join('?' * len(cids))}) AND role='assistant' "
                              "AND ts>=? AND ts<=? AND length(content)>12 ORDER BY ts DESC LIMIT ?", *cids, since, until, limit)
        rows = list(reversed(rows))
        if not rows:
            return []
        loc = self.clock.local
        has_goals = self._has_table("goals")
        has_thoughts = self._has_table("thoughts")
        items = []
        for n, m in enumerate(rows, 1):
            x, place = self.at(tl, m["ts"])
            day = [f"{loc(y[0]):%H:%M}–{loc(y[1]):%H:%M} {y[3]}" for y in tl
                   if y[1] <= m["ts"] and loc(y[0]).date() == loc(m["ts"]).date()][-5:]
            evs = self.store.all("SELECT ts, text FROM events WHERE instance_id=? AND ts<=? AND ts>? ORDER BY ts DESC LIMIT 5",
                                 iid, m["ts"], m["ts"] - 8 * 3600)
            goals_txt = "—"
            if has_goals:
                gs = self.store.all(
                    "SELECT title, progress FROM goals WHERE instance_id=? AND status='active' "
                    "AND created<=? ORDER BY priority DESC, updated DESC LIMIT 5",
                    iid, m["ts"],
                )
                if gs:
                    goals_txt = "; ".join(f"{g['title']} ({int(round(float(g['progress'] or 0) * 100))}%)" for g in gs)
            ths_txt = "—"
            if has_thoughts:
                ths = self.store.all(
                    "SELECT ts, text FROM thoughts WHERE instance_id=? AND kind='bg' AND ts<=? AND ts>? "
                    "ORDER BY ts DESC LIMIT 3",
                    iid, m["ts"], m["ts"] - 8 * 3600,
                )
                if ths:
                    ths_txt = "; ".join(f"{loc(th['ts']):%H:%M} {str(th['text'])[:120]}" for th in ths)
            items.append(f"#{n} [{loc(m['ts']):%d.%m %H:%M}] она написала: «{m['content'][:300]}»\n"
                         f"   в этот момент: {x[3] if x else '?'} ({self.place_name(place)})\n"
                         f"   до этого сегодня: {'; '.join(day) or '—'}\n"
                         f"   события за 8 ч: {'; '.join(self.ev_line(e) for e in evs) or '—'}\n"
                         f"   активные цели (планы, не факты): {goals_txt}\n"
                         f"   недавние внутренние мысли: {ths_txt}")
        try:
            raw = await mind.llm.chat("smart", [{"role": "user", "content": JUDGE.format(
                name=mind.char.name, items="\n\n".join(items))}], max_tokens=900, temperature=0.2)
        except Exception as e:
            log.warning("проверка моделью не удалась: %s", e)
            return [finding("заметка", "модель", until, f"проверка моделью не удалась: {str(e)[:120]}")]
        data = parse_json(raw) or {}
        out = []
        for it in data.get("issues") or []:
            try:
                m = rows[int(it.get("n")) - 1]
            except (TypeError, ValueError, IndexError):
                continue
            out.append(finding("противоречие", "модель", m["ts"], f"«{m['content'][:80]}» — {str(it.get('why', ''))[:200]}"))
        return out

    def text(self, report):
        """Отчёт для консоли и /audit."""
        loc = self.clock.local
        s = report["stats"]
        lines = [f"Проверка за {s.get('days', 0)} дн: её сообщений {s.get('her_messages', 0)}, его {s.get('his_messages', 0)}, "
                 f"первой писала {s.get('first_messages', 0)}, ответ обычно через {s.get('reply_median', '—')}, "
                 f"событий {s.get('events', 0)}, ночей {s.get('nights', 0)}."]
        if s.get("hours"):
            lines.append("Часы по занятиям: " + ", ".join(f"{k} {v}" for k, v in s["hours"].items()))
        f = report["findings"]
        if not f:
            lines.append("Противоречий не найдено.")
        for x in f:
            lines.append(f"[{x['level']}] {loc(x['ts']):%d.%m %H:%M} — {x['text']}")
        return "\n".join(lines)


def dumps(report, clock):
    return json.dumps({**report, "findings": [dict(f, ts=f"{clock.local(f['ts']):%d.%m %H:%M}") for f in report["findings"]]},
                      ensure_ascii=False, indent=1)
