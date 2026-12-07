"""Сценарии разговоров с настоящей моделью: «спросил, что делает», «написал ночью», «ему плохо»…

Каждый сценарий — в scenarios/<мир>.yaml: когда, какое отношение, что она знает, чем занята, что он
пишет, чего ждать. Ядро собирается целиком (жизнь, память, доступность, детектор повторов), модель —
настоящая (из .env), мессенджер и часы — поддельные: ночь «проходит» мгновенно, сеть нужна только модели.

Проверки:
- по правилам: ответила / промолчала, есть нужное слово, нет запретного, без сбоев «█», не длиннее N,
  петли и обещания появились;
- всегда: ответ в JSON, без «как ИИ-ассистент» и списков, по-русски;
- судья (роль smart): прочитал разговор и сказал, выполнено ли то, что написано в judge.

    .venv\\Scripts\\python.exe tools\\scenarios.py              все сценарии
    .venv\\Scripts\\python.exe tools\\scenarios.py kot crisis   только эти
    .venv\\Scripts\\python.exe tools\\scenarios.py --repeat 3   каждый по 3 раза (модель случайна)
"""
import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime
from pathlib import Path

import yaml

from .clock import FakeClock
from .platforms.base import Incoming, Platform
from .store import Store
from .textutil import parse_json

log = logging.getLogger("scenarios")
ROOT = Path(__file__).resolve().parent.parent
ASSISTANTISMS = ["как ии", "языковая модель", "чем могу помочь", "я всего лишь программа", "как искусственный интеллект",
                 "я не могу испытывать", "ассистент", "openai", "anthropic", "chatgpt"]
JUDGE = """Ты оцениваешь ответы цифрового персонажа {name} в переписке. Ниже — что было известно о ситуации и сама переписка.

СИТУАЦИЯ: {context}

ПЕРЕПИСКА:
{dialog}

КРИТЕРИЙ: {criterion}

Оцени строго, но по сути: мелкие стилистические шероховатости не провал. Верни только JSON:
{{"ok": true или false, "score": 1-5, "why": "одной-двумя фразами — почему"}}"""


class ScenarioPlatform(Platform):
    name = "telegram"
    limit = 4000

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.sent, self.reactions, self.files, self.n = [], [], {}, 0

    async def send(self, chat_id, text, reply_to=None, markup=None):
        self.n += 1
        self.sent.append({"ts": self.clock.time(), "text": text})
        return f"s{self.n}"

    def can_react(self, emoji):
        return True

    async def react(self, chat_id, msg_id, emoji):
        self.reactions.append(emoji)
        return True

    async def download(self, ref):
        return self.files[ref]


class NullSearch:
    async def find(self, q):
        return ""


def load(world="pur01", suite=None):
    path = ROOT / "scenarios" / f"{world}.yaml"
    scs = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    s_key = (suite or "").strip().lower()
    if not s_key or s_key == "all":
        return scs
    if s_key == "quick":
        return [s for s in scs if bool(s.get("quick"))]
    if s_key == "agi":
        return [s for s in scs if str(s.get("suite", "core")).strip().lower() == "agi"]
    if s_key == "core":
        return [s for s in scs if str(s.get("suite", "core")).strip().lower() == "core"]
    return [s for s in scs if str(s.get("suite", "core")).strip().lower() == s_key]


def _extract_actions(raws):
    out = []
    for r in raws or []:
        parsed = parse_json(r)
        if not isinstance(parsed, dict):
            continue
        acts = parsed.get("actions")
        if not isinstance(acts, list):
            continue
        for a in acts:
            if isinstance(a, dict) and a.get("type"):
                t = str(a.get("type")).strip().lower()
                if t:
                    out.append(t)
    return out


class Runner:
    def __init__(
        self,
        llm_factory=None,
        tz="Europe/Moscow",
        reply_timeout=180,
        seed=None,
        chat_model=None,
        smart_model=None,
        judge_model=None,
        vision_model=None,
        search_factory=None,
    ):
        self.llm_factory = llm_factory
        self.tz = tz
        self.reply_timeout = reply_timeout
        self.seed = seed
        self.chat_model = (chat_model or "").strip() or None
        self.smart_model = (smart_model or "").strip() or None
        self.judge_model = (judge_model or "").strip() or None
        self.vision_model = (vision_model or "").strip() or None
        self.search_factory = search_factory

    async def run(self, sc):
        """→ {"id", "title", "suite", "category", "ok", "checks", "checks_passed", "checks_total",
              "dialog", "judge", "judge_score", "took", "calls", "actions_used",
              "json_clean_rate", "prompt_tokens", "completion_tokens", "errors"}"""
        from .app import build
        from .llm import Gateway
        t_real = time.time()
        start = datetime.strptime(sc.get("at", "2026-11-10 19:30"), "%Y-%m-%d %H:%M").replace(
            tzinfo=__import__("zoneinfo").ZoneInfo(self.tz))
        clock = FakeClock(start)
        store = Store(":memory:")
        for role, val in (("chat", self.chat_model), ("smart", self.smart_model), ("vision", self.vision_model)):
            if val:
                store.set_setting(f"model.{role}", val)
        plat = ScenarioPlatform(clock)
        llm = self.llm_factory(store, clock) if self.llm_factory else Gateway(store, clock)
        search = self.search_factory(store, clock) if self.search_factory else NullSearch()
        raws, errors = [], []
        in_judge = False
        orig_chat = llm.chat

        async def chat(role, messages, **kw):
            try:
                out = await orig_chat(role, messages, **kw)
            except Exception as e:
                if not in_judge:
                    errors.append(f"{role}: {str(e)[:160]}")
                raise
            if role == "chat" and not in_judge:
                raws.append(out)
            return out
        llm.chat = chat
        rng = random.Random(self.seed) if self.seed is not None else None
        mind, life = build({"telegram": plat}, clock=clock, store=store, llm=llm, search=search, rng=rng)
        mind.is_allowed = lambda platform, ext_id: True
        mind.is_admin = lambda platform, ext_id: True
        mind.ident.owner_accounts = lambda: {("telegram", "111")}
        store.set_setting("fast", "0")  # сценарии — всегда с её жизнью: сон, глушь, паузы (даже если в .env FAST_MODE=1)
        # он, разговор и копия её жизни — без первого сообщения
        uid = mind.ident.user_for("telegram", "111", "Алекс")
        chat_row = mind.ident.chat("telegram", "111", "dm", "Алекс", uid)
        cid = chat_row["conv_id"]
        conv = mind.ident.conv(cid)
        iid = conv["instance_id"]
        mind.relation(iid, uid)
        if "bond" in sc:
            store.run("UPDATE relations SET bond=? WHERE instance_id=? AND user_id=?", float(sc["bond"]), iid, uid)
        if sc.get("nickname"):
            store.run("UPDATE relations SET nickname=? WHERE instance_id=? AND user_id=?", sc["nickname"], iid, uid)
        for f in sc.get("facts", []):
            store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)", iid,
                      None if f.get("kind") == "self" else uid, f["text"], f.get("kind", "fact"), int(f.get("importance", 3)),
                      clock.time() - 5 * 86400)
        for k, (role, text) in enumerate(sc.get("history", [])):
            store.run("INSERT INTO messages(conv_id, platform, chat_ext, role, user_id, content, ts) VALUES(?,?,?,?,?,?,?)",
                      cid, "telegram", "111", role, uid if role == "user" else None, text,
                      clock.time() - 3600 + k * 60)
        if sc.get("history"):
            mind.patch_conv(cid, answered_id=mind.last_user_id(cid))
        self.base = store.val("SELECT COALESCE(MAX(id), 0) FROM messages")
        mind.sim.step(iid)
        if sc.get("doing"):
            st = mind.sim.get(iid)
            if st.get("act"):
                mind.sim.finish(iid, st, clock.time(), silent=True)
            t0 = clock.time() - float(sc.get("doing_ago_min", 10)) * 60
            mind.sim.begin(iid, st, sc["doing"], t0, t0 + float(sc.get("doing_min", 90)) * 60)
            st["place"] = mind.sim.place_at(st, clock.time())
            mind.sim.save(iid, st)
        if sc.get("free"):
            real = mind.sim.availability

            def free(i, now):
                at, reason, mode = real(i, now)
                return (at, reason, mode) if mode == "asleep" else (now, "", "free")
            mind.sim.availability = free
        events = []
        for ev in sc.get("events", []):
            store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,0)",
                      iid, clock.time() - float(ev.get("ago_min", 60)) * 60, "test", ev["text"], int(ev.get("sig", 3)), "sim")
            events.append(ev["text"])
        if getattr(mind, "cognition", None):
            cog = mind.cognition
            t_seed = clock.time()
            for g in sc.get("goals", []):
                gid = cog.goals.add(
                    iid,
                    title=g["title"],
                    domain=g.get("domain", "life"),
                    why=g.get("why", ""),
                    priority=int(g.get("priority", 2)),
                    bias_act=g.get("bias_act", ""),
                    bias_project=g.get("bias_project", ""),
                    now=t_seed,
                )
                if gid and (g.get("progress") is not None or g.get("status")):
                    cog.goals.set_status(
                        iid, gid, g.get("status", "active"),
                        progress=g.get("progress"), now=t_seed,
                    )
            for b in sc.get("beliefs", []):
                cog.beliefs.add_or_reinforce(
                    iid,
                    b.get("domain", "general"),
                    b["rule"],
                    confidence=float(b.get("confidence", 0.7)),
                    about_user_id=uid if b.get("domain") == "social" else None,
                    now=t_seed,
                )
            for idx, w in enumerate(sc.get("workspace", [])):
                cog.workspace.put(
                    iid,
                    w.get("slot", "thought"),
                    w.get("key", f"sc:{idx}"),
                    w["content"],
                    salience=float(w.get("salience", 0.7)),
                    now=t_seed,
                )
            for th in sc.get("thoughts", []):
                sal = float(th.get("salience", 0.75))
                kind = str(th.get("kind", "bg"))
                shared = 0 if th.get("share_worthy") else 2
                tid = store.run(
                    "INSERT INTO thoughts(instance_id, conv_id, kind, trigger, text, salience, shared, ts) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    iid, None, kind, "scenario", th["text"], sal, shared,
                    t_seed - float(th.get("ago_min", 30)) * 60,
                )
                if kind == "bg":
                    cog.workspace.put(iid, "thought", f"bg:{tid}", th["text"][:180], salience=sal, now=t_seed)
            for c in sc.get("concepts", []):
                cid_c = cog.learning.learn_concept(
                    iid,
                    c["name"],
                    summary=c.get("summary", ""),
                    domain=c.get("domain", "general"),
                    gaps=c.get("gaps"),
                    source=c.get("source", "scenario"),
                    now=t_seed,
                )
                if cid_c and c.get("mastery") is not None:
                    m_val = max(0.05, min(0.99, float(c["mastery"])))
                    store.run("UPDATE concepts SET mastery=? WHERE id=?", m_val, cid_c)
            for ln in sc.get("concept_links", []):
                cog.learning.link_concepts(
                    iid,
                    ln["src"],
                    ln["dst"],
                    relation=ln.get("relation", "related"),
                    note=ln.get("note", ""),
                    strength=float(ln.get("strength", 0.75)),
                    now=t_seed,
                )
            for af in sc.get("affect", []):
                cog.affect.tag(
                    iid,
                    af.get("target_type", "topic"),
                    af["target_key"],
                    label=af.get("label", ""),
                    valence=float(af.get("valence", 0.0)),
                    arousal=float(af.get("arousal", 0.3)),
                    note=af.get("note", ""),
                    now=t_seed,
                )
            if isinstance(sc.get("tom"), dict) and sc["tom"]:
                tom_data = dict(sc["tom"])
                if "confidence" in tom_data and "mood_confidence" not in tom_data:
                    tom_data["mood_confidence"] = tom_data["confidence"]
                cog.tom.update_from_reflection(iid, uid, tom_data, now=t_seed)
            for cl in sc.get("claims", []):
                cog.epistemic.record_claim(
                    iid,
                    cl["claim"],
                    source_kind=cl.get("source_kind", "user_claim"),
                    reliability=cl.get("reliability"),
                    evidence=cl.get("evidence", ""),
                    now=t_seed,
                )
            for ch in sc.get("chapters", []):
                themes = ch.get("themes") or []
                if isinstance(themes, str):
                    themes = [themes]
                store.run(
                    "INSERT INTO life_chapters("
                    "instance_id, title, summary, period_start, period_end, themes, growth_notes, mood_avg, created"
                    ") VALUES(?,?,?,?,?,?,?,?,?)",
                    iid,
                    ch["title"],
                    ch.get("summary", ""),
                    t_seed - 14 * 86400,
                    t_seed - 86400,
                    json.dumps(list(themes), ensure_ascii=False),
                    ch.get("growth_notes", ""),
                    float(ch.get("mood_avg", 0.2)),
                    t_seed,
                )
            for it in sc.get("interests", []):
                iid_int = cog.narrative.touch_interest(
                    iid,
                    it["topic"],
                    delta=float(it.get("delta", 0.15)),
                    origin=it.get("origin", "scenario"),
                    now=t_seed,
                )
                if iid_int and it.get("weight") is not None:
                    w_val = max(0.05, min(1.0, float(it["weight"])))
                    store.run("UPDATE interests SET weight=? WHERE id=?", w_val, iid_int)
            for pr in sc.get("prospective", []):
                cog.prospective.add_item(
                    iid,
                    pr["title"],
                    kind=pr.get("kind", "recurring_plan"),
                    schedule=pr.get("schedule"),
                    user_id=uid if pr.get("user_id") is not None else None,
                    confidence=float(pr.get("confidence", 0.8)),
                    source=pr.get("source", "scenario"),
                    now=t_seed,
                )
            for cr in sc.get("creative", []):
                pid = cog.creative.create(
                    iid,
                    cr["title"],
                    kind=cr.get("kind", "note"),
                    inspiration=cr.get("inspiration", ""),
                    steps=cr.get("steps"),
                    now=t_seed,
                )
                if pid and (cr.get("artifact") is not None or cr.get("status")):
                    if cr.get("artifact") is not None and cr.get("status"):
                        store.run(
                            "UPDATE creative_projects SET artifact=?, status=?, updated=? WHERE id=?",
                            str(cr["artifact"]), str(cr["status"]), t_seed, pid,
                        )
                    elif cr.get("artifact") is not None:
                        store.run(
                            "UPDATE creative_projects SET artifact=?, updated=? WHERE id=?",
                            str(cr["artifact"]), t_seed, pid,
                        )
                    elif cr.get("status"):
                        store.run(
                            "UPDATE creative_projects SET status=?, updated=? WHERE id=?",
                            str(cr["status"]), t_seed, pid,
                        )
            if isinstance(sc.get("calibration"), dict) and sc["calibration"]:
                from .cognition.calibration import clamp_params
                cal_params = clamp_params(sc["calibration"])
                store.run("UPDATE style_calibration SET active=0 WHERE instance_id=? AND active=1", iid)
                store.run(
                    "INSERT INTO style_calibration("
                    "instance_id, version, params, metrics, changelog, active, created"
                    ") VALUES(?,1,?,'{}','scenario',1,?)",
                    iid, json.dumps(cal_params, ensure_ascii=False), t_seed,
                )

        checks, n = [], 1
        for step in sc.get("steps", []):
            if "say" in step or "photo" in step:
                n += 1
                atts, media = [], []
                if step.get("photo"):
                    data = (ROOT / "scenarios" / step["photo"]).read_bytes()
                    plat.files["ph"] = data
                    atts = [{"kind": "image", "label": "фото", "ref": "ph", "mime": "image/png" if step["photo"].endswith(".png")
                             else "image/jpeg", "size": len(data)}]
                    media = ["фото"]
                await mind.on_incoming(self.incoming(step.get("say", ""), n, media, atts))
                await self.wait_reply(mind, life, clock, cid, plat, step.get("within_min", 3))
            elif "wait_min" in step:
                end = clock.time() + float(step["wait_min"]) * 60
                while clock.time() < end:
                    clock.t = min(end, clock.t + 60)
                    await life.tick()
                    await self.settle(mind)  # она пишет — ждём настоящую модель, часы стоят
            elif step.get("reflect"):
                await mind.memory.reflect(cid)
            elif step.get("nudge"):
                async with mind.lock(cid):
                    await mind.reply(cid, nudged=True)
            elif "expect_now" in step:
                checks += self.expect(step["expect_now"], mind, plat, cid, iid, raws, label="на этот момент: ")
        await self.settle(mind)
        checks += self.expect(sc.get("expect", {}), mind, plat, cid, iid, raws)
        if errors:
            checks.append((False, "модель отвечала без сбоев — сбоев " + str(len(errors)) + ": " + "; ".join(errors[:3])))
        checks += self.always(plat, raws)
        dialog = self.dialog(mind, cid)
        verdict = None
        judge_score = None
        her_any = mind.store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='assistant' AND id>?", cid, self.base)
        if sc.get("judge") and not her_any:
            checks.append((False, "судья: она не ответила — судить нечего"))
            judge_score = 0
        elif sc.get("judge"):
            in_judge = True
            try:
                verdict = await self.judge(mind, sc, dialog, events)
            finally:
                in_judge = False
            if isinstance(verdict, dict) and verdict.get("score") is not None and not isinstance(verdict.get("score"), bool):
                try:
                    judge_score = max(0, min(5, int(round(float(verdict["score"])))))
                except (TypeError, ValueError):
                    judge_score = None
            checks.append((bool(verdict.get("ok")), f"судья: {verdict.get('why', '')} ({verdict.get('score', '?')}/5)"))
        bad_json = [r for r in raws if parse_json(r) is None]
        json_clean_rate = (len(raws) - len(bad_json)) / max(1, len(raws))
        actions_used = _extract_actions(raws)
        tok_row = store.one("SELECT COALESCE(SUM(ptok),0) AS p, COALESCE(SUM(ctok),0) AS c FROM llm_calls")
        prompt_tokens = int(tok_row["p"] or 0) if tok_row else 0
        completion_tokens = int(tok_row["c"] or 0) if tok_row else 0
        checks_passed = sum(1 for c, _ in checks if c)
        checks_total = len(checks)
        await mind.llm.close() if hasattr(mind.llm, "close") else None
        return {
            "id": sc["id"],
            "title": sc.get("title", sc["id"]),
            "suite": sc.get("suite", "core"),
            "category": sc.get("category", "core"),
            "ok": all(c for c, _ in checks),
            "checks": checks,
            "checks_passed": checks_passed,
            "checks_total": checks_total,
            "dialog": dialog,
            "judge": verdict,
            "judge_score": judge_score,
            "took": time.time() - t_real,
            "calls": len(raws),
            "actions_used": actions_used,
            "json_clean_rate": json_clean_rate,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "errors": list(errors),
        }

    @staticmethod
    def incoming(text, n, media=None, atts=None):
        return Incoming(platform="telegram", chat_id="111", chat_kind="dm", chat_title="Алекс", user_id="111",
                        user_name="Алекс", text=text, msg_id=f"m{n}", media=media or [], attachments=atts or [])

    async def settle(self, mind):
        """Пока у неё идут дела с моделью (ответ, обещание, рефлексия) — ждём по-настоящему."""
        await self.drain(mind)
        deadline = time.time() + self.reply_timeout
        poll = 0.05 if self.llm_factory else 0.3
        while any(not t.done() for t in mind.tasks) and time.time() < deadline:
            await asyncio.sleep(poll)

    @staticmethod
    async def drain(mind, rounds=200):
        for _ in range(rounds):
            await asyncio.sleep(0)
            if not any(not t.done() for t in mind.tasks):
                return

    async def wait_reply(self, mind, life, clock, cid, plat, within_min):
        """Ждём её ответа: модель настоящая (секунды), а «её» минуты идут по поддельным часам."""
        before = len(plat.sent)
        deadline = time.time() + self.reply_timeout
        end = clock.time() + within_min * 60
        poll = 0.05 if self.llm_factory else 0.3
        while time.time() < deadline:
            await asyncio.sleep(poll)
            busy = any(not t.done() for t in mind.tasks)
            if len(plat.sent) > before and not busy:
                return True
            if not busy:
                if clock.time() >= end:
                    return len(plat.sent) > before
                clock.t = min(end, clock.t + 30)
                await life.tick()
        return len(plat.sent) > before

    # ---------- проверки ----------
    def expect(self, e, mind, plat, cid, iid, raws, label=""):
        out = []
        hers = [m["content"] for m in mind.store.all("SELECT content FROM messages WHERE conv_id=? AND role='assistant' "
                                                     "AND id>? ORDER BY id", cid, self.base)]
        text = "\n".join(hers).lower()
        if "replied" in e:
            out.append((bool(hers) == bool(e["replied"]), label + ("ответила" if e["replied"] else "промолчала")
                        + f" (её сообщений: {len(hers)})"))
        if e.get("any"):
            out.append((any(w.lower() in text for w in e["any"]), label + f"есть одно из: {', '.join(e['any'])}"))
        for w in e.get("all", []):
            out.append((w.lower() in text, label + f"есть «{w}»"))
        for w in e.get("none", []):
            out.append((w.lower() not in text, label + f"нет «{w}»"))
        for rx in e.get("regex_none", []):
            out.append((not re.search(rx, text, re.I), label + f"нет /{rx}/"))
        if e.get("no_glitch"):
            out.append(("█" not in "".join(p["text"] for p in plat.sent), label + "без сбоев «█»"))
        if e.get("max_chars"):
            out.append((len(text) <= e["max_chars"], label + f"не длиннее {e['max_chars']} знаков ({len(text)})"))
        if e.get("max_messages"):
            out.append((len(hers) <= e["max_messages"], label + f"не больше {e['max_messages']} сообщений ({len(hers)})"))
        if e.get("loops_min"):
            n = mind.store.val("SELECT COUNT(*) FROM loops WHERE instance_id=?", iid)
            out.append((n >= e["loops_min"], label + f"запомнила его дело (петель: {n})"))
        if e.get("facts_any"):
            facts = " ".join(r["text"] for r in mind.store.all("SELECT text FROM facts WHERE instance_id=?", iid)).lower()
            out.append((any(w.lower() in facts for w in e["facts_any"]), label + f"в фактах: {', '.join(e['facts_any'])}"))
        if e.get("task"):
            n = mind.store.val("SELECT COUNT(*) FROM tasks WHERE instance_id=? AND kind=?", iid, e["task"])
            out.append((n > 0, label + f"появилась задача «{e['task']}»"))
        if e.get("story"):
            told = (mind.store.get_state("instances", iid).get("story_told") or {})
            out.append((any(e["story"] in v for v in told.values()), label + f"откровение «{e['story']}» отмечено"))
        if e.get("reaction"):
            out.append((bool(plat.reactions), label + "поставила реакцию"))
        if e.get("goals_min"):
            n = mind.store.val("SELECT COUNT(*) FROM goals WHERE instance_id=? AND status='active'", iid) or 0
            out.append((n >= e["goals_min"], label + f"активных целей: {n} (нужно >= {e['goals_min']})"))
        if e.get("beliefs_min"):
            n = mind.store.val("SELECT COUNT(*) FROM beliefs WHERE instance_id=? AND status='active'", iid) or 0
            out.append((n >= e["beliefs_min"], label + f"активных убеждений: {n} (нужно >= {e['beliefs_min']})"))
        if e.get("action_used"):
            raw_au = e["action_used"]
            need = [raw_au] if isinstance(raw_au, str) else list(raw_au)
            need_l = [str(x).strip().lower() for x in need if str(x).strip()]
            used = set(_extract_actions(raws))
            ok_au = bool(need_l) and all(x in used for x in need_l)
            out.append((ok_au, label + f"использовано действие: {', '.join(need_l)} (было: {', '.join(sorted(used)) or 'нет'})"))
        if e.get("concepts_min"):
            n = mind.store.val("SELECT COUNT(*) FROM concepts WHERE instance_id=?", iid) or 0
            out.append((n >= e["concepts_min"], label + f"понятий: {n} (нужно >= {e['concepts_min']})"))
        if e.get("hypotheses_min"):
            n = mind.store.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=?", iid) or 0
            out.append((n >= e["hypotheses_min"], label + f"гипотез: {n} (нужно >= {e['hypotheses_min']})"))
        if e.get("claims_disputed_min"):
            n = mind.store.val("SELECT COUNT(*) FROM epistemic_claims WHERE instance_id=? AND status='disputed'", iid) or 0
            out.append((n >= e["claims_disputed_min"], label + f"спорных утверждений: {n} (нужно >= {e['claims_disputed_min']})"))
        return out

    @staticmethod
    def always(plat, raws):
        out = []
        bad_json = [r for r in raws if parse_json(r) is None]
        sent = "\n".join(p["text"] for p in plat.sent).lower()
        leak_keys = (
            '"messages"', '"decision"', '"thought"', '"workspace"', '"prediction_error"',
            '"confidence"', '"goal_id"', '"system2"', '"epistemic"', '"somatic"',
            '"budget_scale"', '"curiosity_rate"', '"deliberation"',
        )
        leaked = [k for k in leak_keys if k in sent]
        out.append((not leaked, f"JSON не попал в переписку (с первого раза чистый JSON: {len(raws) - len(bad_json)} из {len(raws)})"
                    + (f" — утекло: {', '.join(leaked)}" if leaked else "")))
        isms = [w for w in ASSISTANTISMS if w in sent]
        out.append((not isms, "без «ассистентских» фраз" + (f": {', '.join(isms)}" if isms else "")))
        lists = [ln for ln in sent.splitlines() if re.match(r"^\s*(\d+[.)]|[-*•])\s+\S", ln)]
        out.append((len(lists) < 2, "без списков"))
        letters = re.findall(r"[a-zа-яё]", sent)
        ru = sum(1 for ch in letters if "а" <= ch <= "я" or ch == "ё")
        out.append((not letters or ru / len(letters) > 0.8, "по-русски"))
        return out

    def dialog(self, mind, cid):
        rows = mind.store.all("SELECT role, content, ts FROM messages WHERE conv_id=? ORDER BY id", cid)
        name = mind.char.name
        return "\n".join(f"[{mind.clock.local(r['ts']):%H:%M}] {name if r['role'] == 'assistant' else 'Он'}: {r['content']}"
                         for r in rows)

    async def judge(self, mind, sc, dialog, events):
        st = mind.sim.get(mind.store.val("SELECT id FROM instances LIMIT 1"))
        ctx = [sc.get("title", sc["id"]), f"отношение {sc.get('bond', mind.char.bond_start)} из 100"]
        if sc.get("doing"):
            ctx.append(f"она в этот момент: {mind.sim.acts.get(sc['doing'], {}).get('name', sc['doing'])}")
        if sc.get("facts"):
            ctx.append("она знает о нём: " + "; ".join(f["text"] for f in sc["facts"]))
        if events:
            ctx.append("с ней недавно было: " + "; ".join(events))
        if sc.get("goals"):
            ctx.append("её активные цели: " + "; ".join(g["title"] for g in sc["goals"]))
        if sc.get("beliefs"):
            ctx.append("её усвоенные уроки: " + "; ".join(b["rule"] for b in sc["beliefs"]))
        if sc.get("thoughts"):
            ctx.append("её недавние внутренние мысли (планы, не свершившиеся события): " + "; ".join(t["text"] for t in sc["thoughts"]))
        if sc.get("concepts"):
            ctx.append("её понятия: " + "; ".join(f"{c['name']}: {c.get('summary', '')[:90]}" for c in sc["concepts"]))
        if isinstance(sc.get("tom"), dict) and sc["tom"]:
            t_info = sc["tom"]
            ctx.append(f"состояние собеседника: настроение={t_info.get('mood', '')}, важно={t_info.get('needs', '')}")
        if sc.get("affect"):
            ctx.append("эмоциональные отклики: " + "; ".join(f"{a.get('label') or a.get('target_key')} (v={a.get('valence')})" for a in sc["affect"]))
        if sc.get("chapters"):
            ctx.append("главы её прошлого: " + "; ".join(f"{ch['title']}: {ch.get('summary', '')[:120]}" for ch in sc["chapters"]))
        if sc.get("prospective"):
            ctx.append("её планы/расписание: " + "; ".join(p["title"] for p in sc["prospective"]))
        if sc.get("creative"):
            ctx.append("её творческие проекты: " + "; ".join(c["title"] for c in sc["creative"]))
        ctx.append(f"заряд {st.get('charge', 0):.0f}%")
        prev_smart = mind.store.setting("model.smart")
        if self.judge_model:
            mind.store.set_setting("model.smart", self.judge_model)
        try:
            raw = await mind.llm.chat("smart", [{"role": "user", "content": JUDGE.format(
                name=mind.char.name, context="; ".join(ctx), dialog=dialog[-6000:], criterion=sc["judge"])}],
                max_tokens=300, temperature=0.1)
        except Exception as e:
            return {"ok": False, "why": f"судья не ответил: {str(e)[:120]}"}
        finally:
            if self.judge_model:
                mind.store.set_setting("model.smart", prev_smart)
        return parse_json(raw) or {"ok": False, "why": f"судья ответил не JSON: {(raw or '')[:120]}"}


def report_md(results, models):
    lines = [f"# Сценарии разговоров — {datetime.now():%d.%m.%Y %H:%M}", "",
             f"Модели: {models}", "",
             f"Прошло: **{sum(r['ok'] for r in results)} из {len(results)}**", ""]
    for r in results:
        lines.append(f"## {'✅' if r['ok'] else '❌'} {r['title']} (`{r['id']}`, {r['took']:.0f} с, вызовов модели: {r['calls']})")
        for ok, what in r["checks"]:
            lines.append(f"- {'✓' if ok else '✗'} {what}")
        lines += ["", "```", r["dialog"], "```", ""]
    return "\n".join(lines)


__all__ = ["Runner", "load", "report_md", "json"]
