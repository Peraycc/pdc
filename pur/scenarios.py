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


def load(world="pur01"):
    path = ROOT / "scenarios" / f"{world}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) or []


class Runner:
    def __init__(self, llm_factory=None, tz="Europe/Moscow", reply_timeout=180, seed=None):
        self.llm_factory = llm_factory
        self.tz = tz
        self.reply_timeout = reply_timeout
        self.seed = seed

    async def run(self, sc):
        """→ {"id", "ok", "checks": [(ok, что)], "judge", "dialog", "took", "calls"}"""
        from .app import build
        from .llm import Gateway
        t_real = time.time()
        start = datetime.strptime(sc.get("at", "2026-11-10 19:30"), "%Y-%m-%d %H:%M").replace(
            tzinfo=__import__("zoneinfo").ZoneInfo(self.tz))
        clock = FakeClock(start)
        store = Store(":memory:")
        plat = ScenarioPlatform(clock)
        llm = self.llm_factory(store, clock) if self.llm_factory else Gateway(store, clock)
        raws, errors = [], []
        orig_chat = llm.chat

        async def chat(role, messages, **kw):
            try:
                out = await orig_chat(role, messages, **kw)
            except Exception as e:
                errors.append(f"{role}: {str(e)[:160]}")
                raise
            if role == "chat":
                raws.append(out)
            return out
        llm.chat = chat
        rng = random.Random(self.seed) if self.seed is not None else None
        mind, life = build({"telegram": plat}, clock=clock, store=store, llm=llm, search=NullSearch(), rng=rng)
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
        her_any = mind.store.val("SELECT COUNT(*) FROM messages WHERE conv_id=? AND role='assistant' AND id>?", cid, self.base)
        if sc.get("judge") and not her_any:
            checks.append((False, "судья: она не ответила — судить нечего"))
        elif sc.get("judge"):
            verdict = await self.judge(mind, sc, dialog, events)
            checks.append((bool(verdict.get("ok")), f"судья: {verdict.get('why', '')} ({verdict.get('score', '?')}/5)"))
        await mind.llm.close() if hasattr(mind.llm, "close") else None
        return {"id": sc["id"], "title": sc.get("title", sc["id"]), "ok": all(c for c, _ in checks), "checks": checks,
                "dialog": dialog, "judge": verdict, "took": time.time() - t_real, "calls": len(raws)}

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
        return out

    @staticmethod
    def always(plat, raws):
        out = []
        bad_json = [r for r in raws if parse_json(r) is None]
        sent = "\n".join(p["text"] for p in plat.sent).lower()
        leak_keys = ('"messages"', '"decision"', '"thought"', '"workspace"', '"prediction_error"', '"confidence"', '"goal_id"')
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
        ctx.append(f"заряд {st.get('charge', 0):.0f}%")
        try:
            raw = await mind.llm.chat("smart", [{"role": "user", "content": JUDGE.format(
                name=mind.char.name, context="; ".join(ctx), dialog=dialog[-6000:], criterion=sc["judge"])}],
                max_tokens=300, temperature=0.1)
        except Exception as e:
            return {"ok": False, "why": f"судья не ответил: {str(e)[:120]}"}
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
