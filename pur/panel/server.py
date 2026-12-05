"""Пульт: веб-сервер внутри ядра. Его открывает мини-приложение в Telegram.

Безопасность:
- каждый запрос к /api несёт initData от Telegram (заголовок X-Init-Data);
  подпись проверяется токеном бота, пускаются только TG_ADMIN_IDS, данные не старше суток;
- без initData пускает только с самого ПК (http://127.0.0.1:порт), не через туннель.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from aiohttp import web

from .. import config
from ..llm import ROLES
from ..textutil import human_gap

log = logging.getLogger("panel")
HERE = Path(__file__).resolve().parent
MAX_AGE = 24 * 3600


def check_init_data(init_data, bot_token, max_age=MAX_AGE, now=None):
    """Пользователь Telegram (dict), если подпись верна и данные свежие, иначе None."""
    if not init_data or not bot_token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", "")
    if not got:
        return None
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, got):
        return None
    try:
        if (now or time.time()) - int(pairs.get("auth_date", 0)) > max_age:
            return None
        return json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None


class Panel:
    def __init__(self, mind, port=None):
        self.mind = mind
        self.store, self.ident, self.llm, self.clock = mind.store, mind.ident, mind.llm, mind.clock
        self.port = port or config.PANEL_PORT
        self.url = ""
        self.runner = None
        self.started = time.time()
        self.app = web.Application(middlewares=[self.auth])
        self.app.router.add_get("/", self.index)
        self.app.router.add_get("/api/{name}", self.api)
        self.app.router.add_post("/api/{name}", self.api)

    # ---------- сервер ----------
    async def start(self):
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", self.port)
        await site.start()
        log.info("пульт: http://127.0.0.1:%d", self.port)

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    def is_local(self, request):
        host = request.headers.get("Host", "")
        return (request.remote in ("127.0.0.1", "::1") and "Cf-Connecting-Ip" not in request.headers
                and host.split(":")[0] in ("127.0.0.1", "localhost"))

    @web.middleware
    async def auth(self, request, handler):
        if request.path.startswith("/api/"):
            user = check_init_data(request.headers.get("X-Init-Data", ""), config.TG_TOKEN)
            if user:
                if str(user.get("id")) not in config.TG_ADMINS:
                    log.warning("пульт: чужой пользователь %s", user.get("id"))
                    return web.json_response({"error": "нет доступа"}, status=403)
                request["who"] = user.get("first_name") or str(user.get("id"))
            elif self.is_local(request):
                if request.method == "POST":
                    origin = request.headers.get("Origin", "")
                    if origin and (urlparse(origin).hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
                        return web.json_response({"error": "чужой Origin"}, status=403)
                    if "X-Init-Data" not in request.headers and request.headers.get("X-Pur-Panel") != "1":
                        return web.json_response({"error": "запрос отклонён (CSRF)"}, status=403)
                request["who"] = "локально"
            else:
                return web.json_response({"error": "открой пульт из Telegram"}, status=401)
        resp = await handler(request)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def index(self, request):
        return web.FileResponse(HERE / "index.html")

    async def api(self, request):
        name = request.match_info["name"].replace("-", "_")
        fn = getattr(self, ("do_" if request.method == "POST" else "get_") + name, None)
        if not fn:
            return web.json_response({"error": "нет такого"}, status=404)
        body = {}
        if request.method == "POST":
            raw_body = await request.text()
            if raw_body.strip():
                try:
                    parsed = json.loads(raw_body)
                    body = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    return web.json_response({"error": "некорректный JSON"}, status=400)
            log.info("пульт (%s): %s %s", request.get("who"), name, json.dumps(body, ensure_ascii=False)[:200])
        try:
            data = await fn(request.query if request.method == "GET" else body)
        except web.HTTPException:
            raise
        except Exception as e:
            log.exception("пульт: %s", name)
            return web.json_response({"error": str(e)[:300]}, status=500)
        return web.json_response(data if data is not None else {"ok": True}, dumps=lambda o: json.dumps(o, ensure_ascii=False))

    # ---------- помощники ----------
    def owner_instance(self):
        owner = self.ident.owner_id()
        iid = self.store.val("SELECT id FROM instances WHERE owner_id=?", owner) if owner else None
        return iid or self.store.val("SELECT MIN(id) FROM instances")

    def owner_conv(self):
        owner = self.ident.owner_id()
        return self.store.one("SELECT * FROM convs WHERE kind='dm' AND user_id=?", owner) if owner else None

    def ts(self, t):
        return f"{self.clock.local(t):%d.%m %H:%M}" if t else ""

    @staticmethod
    def num(v, default=0):
        try:
            return int(v)
        except (TypeError, ValueError):
            return default

    def platform_status(self):
        out = []
        for name, p in self.mind.platforms.items():
            ready = True
            if hasattr(p, "ready"):
                ready = p.ready.is_set()
            elif hasattr(p, "bot_id"):
                ready = bool(p.bot_id)
            out.append({"name": name, "ready": ready, "who": getattr(p, "username", "") or (
                str(p.client.user) if hasattr(p, "client") and getattr(p.client, "user", None) else "")})
        return out

    # ---------- «Она» ----------
    async def get_state(self, q):
        mind = self.mind
        conv = self.owner_conv()
        iid = self.owner_instance()
        ist = self.store.get_state("instances", iid) if iid else {}
        bond, stage, nick = None, "", ""
        if conv:
            bond = mind.bond(conv)
            stage = mind.char.stage(bond).get("name", "")
            nick = mind.relation(conv["instance_id"], conv["user_id"]).get("nickname") or ""
        last_bot = self.store.val("SELECT MAX(ts) FROM messages WHERE role='assistant'")
        day_start = self.clock.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return {
            "name": mind.char.name, "world": config.WORLD, "stage_core": "M7: стенд и проверка журнала",
            "now": self.ts(self.clock.time()), "asleep": mind.asleep(), "fast": mind.fast,
            "sleep_hours": f"{mind.char.sleep_from:02.0f}:00–{mind.char.sleep_to:02.0f}:00",
            "day": mind.day_block(), "mood": ist.get("mood", ""),
            "charge": round(mind.sim.get(iid)["charge"]) if mind.sim and iid else None,
            "mood_now": mind.sim.mood_label(mind.sim.get(iid)["mood"]) if mind.sim and iid else "",
            "bond": None if bond is None else round(bond, 1), "stage": stage, "nickname": nick,
            "platforms": self.platform_status(), "panel_url": self.url,
            "startup": getattr(mind, "startup", None),
            "uptime": human_gap(time.time() - self.started),
            "last_reply": self.ts(last_bot), "last_reply_ago": human_gap(self.clock.time() - last_bot) if last_bot else "",
            "today": {
                "in": self.store.val("SELECT COUNT(*) FROM messages WHERE role='user' AND ts>=?", day_start),
                "out": self.store.val("SELECT COUNT(*) FROM messages WHERE role='assistant' AND ts>=?", day_start),
                "llm": self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=?", day_start),
                "llm_fail": self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=? AND ok=0", day_start),
            },
            "open_tasks": self.store.val("SELECT COUNT(*) FROM tasks WHERE status='open'"),
            "unanswered": sum(1 for c in self.store.all("SELECT id FROM convs")
                              if mind.last_user_id(c["id"]) > mind.conv_state(c["id"]).get("answered_id", 0)),
        }

    async def do_fast(self, b):
        on = bool(b.get("on"))
        self.store.set_setting("fast", "1" if on else "0")
        return {"fast": self.mind.fast}

    # ---------- разговоры ----------
    async def get_convs(self, q):
        out = []
        for c in self.store.all("SELECT * FROM convs ORDER BY id"):
            st = self.mind.conv_state(c["id"])
            last = self.store.one("SELECT role, content, ts FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT 1", c["id"])
            chats = self.ident.chats_of(c["id"])
            title = c["title"] or (self.ident.name(c["user_id"]) if c["kind"] == "dm" else "группа")
            out.append({
                "id": c["id"], "kind": c["kind"], "title": title, "server": st.get("server", ""),
                "chats": [{"platform": x["platform"], "ext_id": x["ext_id"], "title": x["title"],
                           "enabled": bool(x["enabled"])} for x in chats],
                "count": self.store.val("SELECT COUNT(*) FROM messages WHERE conv_id=?", c["id"]),
                "last": (last or {}).get("content", "")[:120], "last_role": (last or {}).get("role", ""),
                "last_ts": self.ts((last or {}).get("ts")), "sort": (last or {}).get("ts") or 0,
                "unanswered": self.mind.last_user_id(c["id"]) > st.get("answered_id", 0),
                "thoughts": bool(st.get("show_thoughts")),
                "bond": round(self.mind.bond(c), 1),
            })
        out.sort(key=lambda x: -x["sort"])
        return out

    async def get_conv(self, q):
        cid = self.num(q.get("id"))
        conv = self.ident.conv(cid)
        if not conv:
            raise web.HTTPNotFound()
        st = self.mind.conv_state(cid)
        limit = min(self.num(q.get("limit"), 60), 300)
        msgs = self.mind.recent(cid, limit)
        return {
            "id": cid, "kind": conv["kind"], "summary": st.get("summary", ""),
            "since_reflect": st.get("since_reflect", 0), "thoughts": bool(st.get("show_thoughts")),
            "last_thought": self.mind.last_thought.get(cid, ""),
            "messages": [{"role": m["role"], "text": m["content"], "ts": self.ts(m["ts"]),
                          "platform": m["platform"]} for m in msgs],
            "repeats": {"avoid": self.mind.repeats.avoid(self.mind.mine(cid)), "caught": st.get("rep_caught", 0),
                        "last": st.get("rep_last") or [], "ts": self.ts(st["rep_ts"]) if st.get("rep_ts") else ""},
        }

    async def do_nudge(self, b):
        cid = self.num(b.get("id"))

        async def go():
            async with self.mind.lock(cid):
                await self.mind.reply(cid, nudged=True)
        self.mind.spawn(go())
        return {"ok": True}

    async def do_thoughts(self, b):
        cid = self.num(b.get("id"))
        self.mind.patch_conv(cid, show_thoughts=int(bool(b.get("on"))))
        return {"ok": True}

    async def do_reflect(self, b):
        cid = self.num(b.get("id"))
        self.mind.patch_conv(cid, since_reflect=max(4, self.mind.conv_state(cid).get("since_reflect", 0)))
        await self.mind.memory.reflect(cid)
        return {"summary": self.mind.conv_state(cid).get("summary", "")}

    async def do_chat_enabled(self, b):
        self.ident.set_enabled(b.get("platform", ""), b.get("ext_id", ""), bool(b.get("on")))
        return {"ok": True}

    async def do_say(self, b):
        """Подтолкнуть её написать в разговор по поводу (как будто сама решила)."""
        cid = self.num(b.get("id"))
        why = str(b.get("text") or "").strip()[:500]
        if not why:
            return {"error": "пустой повод"}
        self.mind.spawn(self.mind.speak(cid, f"Тебе захотелось написать самой: {why}"))
        return {"ok": True}

    # ---------- память ----------
    async def get_memory(self, q):
        iid = self.owner_instance()
        if not iid:
            return {"facts": [], "notes": [], "diary": [], "people": [], "bond_log": [], "loops": [], "fts": False}
        facts = self.store.all("SELECT f.id, f.text, f.ts, f.about, f.source, f.kind, f.importance, f.used, f.replaced_by "
                               "FROM facts f WHERE instance_id=? ORDER BY importance DESC, id DESC LIMIT 400", iid)
        by_id = {f["id"]: f["text"] for f in facts}
        for f in facts:
            f["about"] = self.ident.name(f["about"]) if f["about"] else ("она о себе" if f["kind"] == "self" else "чат")
            f["ts"] = self.ts(f["ts"])
            f["used"] = self.ts(f["used"]) if f["used"] else ""
            f["old"] = f["replaced_by"] is not None
            f["new_text"] = by_id.get(f["replaced_by"], "") if f["replaced_by"] else ""
        loops = self.store.all("SELECT id, text, ask, due, status, created, user_id FROM loops WHERE instance_id=? "
                               "ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'asked' THEN 1 ELSE 2 END, due DESC LIMIT 60", iid)
        for x in loops:
            x["when"] = self.ts(x["due"])
            x["in"] = human_gap(x["due"] - self.clock.time()) if x["due"] > self.clock.time() else ""
            x["who"] = self.ident.name(x["user_id"]) if x["user_id"] else ""
        notes = self.store.all("SELECT id, day, text FROM diary WHERE instance_id=? AND kind='note' ORDER BY id DESC LIMIT 100", iid)
        diary = self.store.all("SELECT id, day, text FROM diary WHERE instance_id=? AND kind='day' ORDER BY id DESC LIMIT 60", iid)
        people = self.store.all("SELECT user_id, scope, text, ts FROM people WHERE instance_id=? ORDER BY ts DESC", iid)
        for p in people:
            p["name"] = self.ident.name(p["user_id"])
            p["ts"] = self.ts(p["ts"])
        conv = self.owner_conv()
        bond_log = []
        if conv:
            bond_log = self.store.all("SELECT delta, reason, ts FROM bond_log WHERE instance_id=? AND user_id=? "
                                      "ORDER BY id DESC LIMIT 40", conv["instance_id"], conv["user_id"])
            for r in bond_log:
                r["ts"] = self.ts(r["ts"])
                r["delta"] = round(r["delta"], 2)
        return {"facts": facts, "notes": notes, "diary": diary, "people": people, "bond_log": bond_log, "loops": loops,
                "fts": bool(self.mind.recall and self.mind.recall.fts)}

    async def do_fact_delete(self, b):
        iid = self.owner_instance()
        if iid:
            self.store.run("DELETE FROM facts WHERE id=? AND instance_id=?", self.num(b.get("id")), iid)

    async def do_fact_add(self, b):
        text = str(b.get("text") or "").strip()[:300]
        conv = self.owner_conv()
        kind = str(b.get("kind") or "fact")
        if text and conv:
            self.store.run("INSERT INTO facts(instance_id, about, text, source, ts, kind, importance) VALUES(?,?,?,?,?,?,?)",
                           conv["instance_id"], None if kind == "self" else conv["user_id"], text, "panel",
                           self.clock.time(), kind, max(1, min(5, self.num(b.get("importance"), 3))))

    async def do_fact_importance(self, b):
        iid = self.owner_instance()
        if iid:
            self.store.run("UPDATE facts SET importance=? WHERE id=? AND instance_id=?",
                           max(1, min(5, self.num(b.get("importance"), 2))), self.num(b.get("id")), iid)

    async def do_loop_set(self, b):
        iid = self.owner_instance()
        status = str(b.get("status") or "closed")
        if iid and status in ("open", "asked", "closed", "expired"):
            self.store.run("UPDATE loops SET status=?, closed=? WHERE id=? AND instance_id=?", status,
                           self.clock.time() if status != "open" else None, self.num(b.get("id")), iid)

    async def do_loop_delete(self, b):
        iid = self.owner_instance()
        if iid:
            self.store.run("DELETE FROM loops WHERE id=? AND instance_id=?", self.num(b.get("id")), iid)

    async def do_loop_add(self, b):
        conv = self.owner_conv()
        text = str(b.get("text") or "").strip()[:200]
        due = self.mind.memory.parse_when(b.get("when"), self.clock.time()) if self.mind.memory else None
        if not (conv and text and due):
            return {"error": "нужно дело и дата (ГГГГ-ММ-ДД или ГГГГ-ММ-ДД ЧЧ:ММ)"}
        self.store.run("INSERT INTO loops(instance_id, conv_id, user_id, text, ask, due, created) VALUES(?,?,?,?,?,?,?)",
                       conv["instance_id"], conv["id"], conv["user_id"], text,
                       str(b.get("ask") or f"как прошло: {text}")[:200], due, self.clock.time())

    async def get_recall(self, q):
        """Что она помнит про … — факты, старая переписка, журнал."""
        text = str(q.get("q") or "").strip()
        iid = self.owner_instance()
        conv = self.owner_conv()
        rec = self.mind.recall
        if not (text and iid and rec):
            return {"facts": [], "messages": [], "events": []}
        facts = rec.search("facts", text, "t.instance_id=? AND t.replaced_by IS NULL", (iid,), limit=12)
        msgs = rec.search("messages", text, "t.conv_id=?", (conv["id"],), limit=8) if conv else []
        evs = rec.search("events", text, "t.instance_id=?", (iid,), limit=8)
        return {"facts": [{"text": f["text"], "kind": f.get("kind"), "importance": f.get("importance")} for f in facts],
                "messages": [{"role": m["role"], "text": m["content"][:300], "ts": self.ts(m["ts"])} for m in msgs],
                "events": [{"text": e["text"], "ts": self.ts(e["ts"])} for e in evs]}

    async def do_diary_delete(self, b):
        iid = self.owner_instance()
        if iid:
            self.store.run("DELETE FROM diary WHERE id=? AND instance_id=?", self.num(b.get("id")), iid)

    async def do_bond(self, b):
        conv = self.owner_conv()
        if not conv:
            return {"error": "нет лички с владельцем"}
        cur = self.mind.bond(conv)
        try:
            target = float(b["value"]) if "value" in b else cur + float(b.get("delta", 0))
        except (TypeError, ValueError):
            return {"error": "нужно число"}
        target = max(0.0, min(100.0, target))
        self.store.run("UPDATE relations SET bond=? WHERE instance_id=? AND user_id=?", target, conv["instance_id"], conv["user_id"])
        self.store.run("INSERT INTO bond_log(instance_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
                       conv["instance_id"], conv["user_id"], target - cur, "пульт", self.clock.time())
        return {"bond": round(target, 1), "stage": self.mind.char.stage(target).get("name", "")}

    # ---------- жизнь ----------
    async def get_life(self, q):
        iid = self.owner_instance()
        events = self.store.all("SELECT id, ts, text, source, significance FROM events WHERE instance_id=? "
                                "ORDER BY ts DESC LIMIT 100", iid) if iid else []
        for e in events:
            e["ts"] = self.ts(e["ts"])
        tasks = self.store.all("SELECT id, kind, text, due, conv_id FROM tasks WHERE status='open' ORDER BY due")
        for t in tasks:
            t["in"] = human_gap(t["due"] - self.clock.time()) if t["due"] > self.clock.time() else "сейчас"
            t["due"] = self.ts(t["due"])
        out = {"day": self.mind.day_block(), "asleep": self.mind.asleep(), "events": events, "tasks": tasks, "sim": None}
        sim = self.mind.sim
        if sim and iid:
            sim.step(iid)
            snap = sim.snapshot(iid)
            loc = self.clock.local
            hm = lambda t: f"{loc(t):%H:%M}" if t else ""  # noqa: E731
            st = sim.get(iid)
            now = snap["t"]
            cur = None
            if snap["act"]:
                total = max(1, (snap["act_end"] or now) - (snap["act_start"] or now))
                cur = {"name": snap["act_name"], "id": snap["act"], "from": hm(snap["act_start"]), "to": hm(snap["act_end"]),
                       "left": human_gap(max(0, snap["act_end"] - now)) if snap["act_end"] else "",
                       "pct": round(100 * min(1, max(0, (now - snap["act_start"]) / total)))}
            avail = sim.availability(iid, now)
            for e in events:
                e["source_ru"] = {"sim": "жизнь", "chat": "из разговора", "panel": "из пульта",
                                  "tricky": "Tricky Towers", "minecraft": "Minecraft"}.get(e["source"], e["source"])
            out["sim"] = {
                "place": snap["place_name"], "signal": snap["signal"], "cur": cur, "chatting": snap["chatting"],
                "charge": snap["charge"], "mood": snap["mood"], "mood_v": snap["mood_v"], "mood_a": snap["mood_a"],
                "needs": snap["needs"], "weather": snap["weather"], "weather_real": snap["weather_real"],
                "light": "светло" if snap["daylight"] else ("темно" if snap["dark"] else "сумерки"),
                "sunrise": hm(snap["sunrise"]), "sunset": hm(snap["sunset"]), "moon": snap["sky"]["moon"],
                "shower": snap["sky"]["shower"], "p03_home": snap["p03_home"], "misha": snap["misha"],
                "studio_day": snap["studio_day"], "projects": snap["projects"],
                "media": [{"kind": k, "title": m.get("title") or "выбирает…", "ep": m.get("ep"), "total": m.get("total")}
                          for k, m in snap["media"].items()],
                "timeline": [{"from": hm(x[0]), "to": hm(x[1]), "text": x[3], "id": x[2]} for x in snap["timeline"]],
                "sees_in": human_gap(max(0, avail[0] - now)) if avail[0] - now > 90 else "сразу",
                "sees_why": avail[1], "traps_next": f"{loc(snap['traps_next']):%d.%m}" if snap.get("traps_next") else "",
                "body": {k: self.mind.sim.body.get(k) for k in ("recharge_want", "low", "critical")},
                "done_projects": [self.mind.sim.project_def(k).get("name", k) for k, p in st["projects"].items() if p.get("done")],
            }
        conv = self.owner_conv()
        if getattr(self.mind, "initiative", None) and conv and iid:
            ini = self.mind.initiative.status(iid, conv)
            now = self.clock.time()
            plan = ini["plan"]
            out["initiative"] = {
                "plan": {"in": human_gap(max(0, plan["at"] - now)), "kind": plan["kind"], "reason": plan["reason"][:200]} if plan else None,
                "candidates": [{"kind": c["kind"], "reason": c["reason"][:160], "score": round(c["score"], 1)} for c in ini["candidates"]],
                "blocked": ini["blocked"], "waiting": ini["waiting"], "today": ini["today"], "cap": ini["cap"],
                "last": human_gap(now - ini["last"]) + " назад" if ini["last"] else "ещё не писала",
                "next_beat": ini["next_beat"], "initiative": ini["initiative"],
            }
        if getattr(self.mind, "chess", None):
            out["chess"] = self.mind.chess.status()
        if getattr(self.mind, "tricky", None):
            out["tricky"] = self.mind.tricky.status()
        senses = getattr(self.mind, "senses", None)
        out["senses"] = {"vision": self.mind.llm.chain("vision")[0][0], "audio": self.mind.llm.chain("audio")[0][0],
                         "ffmpeg": bool(senses and senses.ffmpeg)} if senses else None
        return out

    async def get_audit(self, q):
        """Проверка её жизни на противоречия (правила, без модели)."""
        from ..audit import Audit
        days = min(max(self.num(q.get("days"), 7), 1), 8)
        a = Audit(self.mind)
        rep = a.run(self.owner_instance(), since=self.clock.time() - days * 86400)
        return self.audit_out(rep)

    async def do_judge(self, b):
        """Её сообщения против журнала — моделью smart (за последние 3 дня)."""
        from ..audit import Audit
        found = await Audit(self.mind).judge(self.owner_instance())
        return {"findings": [dict(f, ts=self.ts(f["ts"])) for f in found]}

    def audit_out(self, rep):
        return {"findings": [dict(f, ts=self.ts(f["ts"])) for f in rep["findings"]], "stats": rep["stats"]}

    async def do_event_add(self, b):
        text = str(b.get("text") or "").strip()[:400]
        iid = self.owner_instance()
        if text and iid:
            sig = max(1, min(5, self.num(b.get("significance"), 2)))
            self.store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) "
                           "VALUES(?,?,?,?,?,?,0)", iid, self.clock.time(), "manual", text, sig, "panel")

    async def do_event_delete(self, b):
        iid = self.owner_instance()
        if iid:
            self.store.run("DELETE FROM events WHERE id=? AND instance_id=?", self.num(b.get("id")), iid)

    async def do_task_cancel(self, b):
        iid = self.owner_instance()
        t = self.store.one("SELECT * FROM tasks WHERE id=? AND instance_id=?", self.num(b.get("id")), iid) if iid else None
        if t:
            self.store.run("UPDATE tasks SET status='cancelled' WHERE id=? AND instance_id=?", t["id"], iid)
            if t["kind"] == "later":
                self.mind.patch_conv(t["conv_id"], later_until=0)

    # ---------- модели ----------
    async def get_models(self, q):
        roles = {r: [{"model": m, "provider": p.name} for m, p in self.llm.chain(r)]
                 for r in ROLES}
        overrides = {r: bool(self.store.setting(f"model.{r}")) for r in roles}
        stats = self.llm.stats(self.clock.time() - 86400)
        for s in stats:
            s["lat"] = round(s["lat"], 1) if s["lat"] else None
            s["ptok"] = int(s["ptok"] or 0)
            s["ctok"] = int(s["ctok"] or 0)
        errors = self.store.all("SELECT ts, role, model, err FROM llm_calls WHERE ok=0 ORDER BY id DESC LIMIT 8")
        for e in errors:
            e["ts"] = self.ts(e["ts"])
        return {"roles": roles, "overrides": overrides, "stats": stats, "errors": errors,
                "providers": sorted(self.llm.providers),
                "timeouts": {r: self.llm.timeout(r) for r in ROLES}}

    async def do_model(self, b):
        role = str(b.get("role", ""))
        if role not in ROLES:
            return {"error": f"роль: {', '.join(ROLES)}"}
        value = str(b.get("chain") or "").strip()
        self.store.set_setting(f"model.{role}", value or None)
        return await self.get_models({})

    async def do_model_test(self, b):
        role = str(b.get("role") or "chat")
        t0 = time.time()
        try:
            if role == "tts":
                audio = await self.llm.speak("проверка")
                return {"ok": bool(audio), "text": f"синтезировано {len(audio)} байт", "secs": round(time.time() - t0, 1)}
            text = await self.llm.chat(role, [{"role": "user", "content": "Ответь одним словом: «работаю»."}],
                                       max_tokens=60, temperature=0)
            return {"ok": True, "text": text[:100], "secs": round(time.time() - t0, 1)}
        except Exception as e:
            return {"ok": False, "text": str(e)[:300], "secs": round(time.time() - t0, 1)}

    async def get_model_list(self, q):
        try:
            return {"models": await self.llm.list_models(q.get("provider") or "main")}
        except Exception as e:
            return {"models": [], "error": str(e)[:200]}

    # ---------- лог ----------
    async def get_log(self, q):
        n = min(self.num(q.get("n"), 150), 1000)
        path = config.LOG_DIR / "pur.log"
        if not path.exists():
            return {"lines": []}
        data = await asyncio.to_thread(self._tail, path, n)
        return {"lines": data}

    @staticmethod
    def _tail(path, n):
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
        return lines[-n:]

    # ---------- проверка связи ----------
    async def get_ping(self, q):
        return {"ok": True, "name": self.mind.char.name}
