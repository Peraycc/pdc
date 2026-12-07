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
from ..cognition.beliefs import BeliefStore, VALID_STATUSES as BELIEF_STATUSES, clamp_confidence
from ..cognition.contracts import (
    AGI_TOGGLES,
    MIND_CONFIG_BOUNDS,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)
from ..cognition.goals import VALID_DOMAINS as GOAL_DOMAINS, VALID_STATUSES as GOAL_STATUSES
from ..cognition.learning import LearningEngine, effective_mastery
from ..cognition.metacog import Metacognition
from ..cognition.reasoning import ReasoningEngine
from ..cognition.skills_lib import SkillLibrary
from ..cognition.tom import TheoryOfMind
from ..llm import ROLES
from ..textutil import human_gap

try:
    from ..cognition.mc_planner import AVAILABLE_SKILLS as MC_SKILLS
except ImportError:
    MC_SKILLS = {}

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
            return self._json({"error": str(e)[:300]}, status=500)
        if isinstance(data, web.StreamResponse):
            return data
        return self._json(data if data is not None else {"ok": True})

    def _json(self, data, status=200):
        return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))

    # ---------- помощники ----------
    def _cognition(self):
        return getattr(self.mind, "cognition", None)

    def _learning(self):
        cog = self._cognition()
        eng = getattr(cog, "learning", None) if cog is not None else None
        if eng is not None:
            return eng
        ws = getattr(cog, "workspace", None) if cog is not None else None
        reas = getattr(cog, "reasoning", None) if cog is not None else None
        return LearningEngine(self.store, self.clock, workspace=ws, reasoning=reas)

    def _skills(self):
        cog = self._cognition()
        eng = getattr(cog, "skills", None) if cog is not None else None
        return eng if eng is not None else SkillLibrary(self.store, self.clock)

    def _tom(self):
        cog = self._cognition()
        eng = getattr(cog, "tom", None) if cog is not None else None
        return eng if eng is not None else TheoryOfMind(self.store, self.clock)

    def _reasoning(self):
        cog = self._cognition()
        eng = getattr(cog, "reasoning", None) if cog is not None else None
        if eng is not None:
            return eng
        beliefs = getattr(cog, "beliefs", None) if cog is not None else None
        metacog = getattr(cog, "metacog", None) if cog is not None else None
        return ReasoningEngine(self.store, self.clock, beliefs=beliefs, metacog=metacog)

    def _toggles(self):
        toggles = {"agi.enabled": is_agi_enabled(self.store)}
        for k in AGI_TOGGLES:
            toggles[k] = is_agi_enabled(self.store, k)
        return toggles

    def _format_workspace(self, items):
        out = []
        for it in (items or []):
            row = dict(it)
            row["updated_str"] = self.ts(row.get("updated_ts"))
            row["expires_str"] = self.ts(row.get("expires_at"))
            out.append(row)
        return out

    def _format_goal(self, g):
        row = dict(g)
        steps = row.get("steps")
        if isinstance(steps, str):
            try:
                parsed = json.loads(steps) if steps.strip() else []
                row["steps"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["steps"] = []
        elif not isinstance(steps, list):
            row["steps"] = []
        row["created_str"] = self.ts(row.get("created"))
        row["updated_str"] = self.ts(row.get("updated"))
        row["due_str"] = self.ts(row.get("due"))
        return row

    def _format_thought(self, th):
        row = dict(th)
        row["when"] = self.ts(row.get("ts"))
        return row

    def _format_belief(self, b):
        row = dict(b)
        row["updated_str"] = self.ts(row.get("updated"))
        row["about"] = self.ident.name(row["about_user_id"]) if row.get("about_user_id") else ""
        return row

    def _format_error(self, pe):
        row = dict(pe)
        row["when"] = self.ts(row.get("ts"))
        return row

    def _format_concept(self, c, now=None):
        t = float(now) if now is not None else float(self.clock.time())
        row = dict(c)
        gaps = row.get("gaps")
        if isinstance(gaps, str):
            try:
                parsed = json.loads(gaps) if gaps.strip() else []
                row["gaps"] = parsed if isinstance(parsed, list) else ([gaps] if gaps.strip() else [])
            except ValueError:
                row["gaps"] = [gaps] if gaps.strip() else []
        elif not isinstance(gaps, list):
            row["gaps"] = []
        if "effective_mastery" not in row or row["effective_mastery"] is None:
            row["effective_mastery"] = effective_mastery(row, t)
        if "neighbors" not in row or not isinstance(row.get("neighbors"), list):
            if row.get("id") and row.get("instance_id"):
                row["neighbors"] = self._learning()._neighbors(int(row["instance_id"]), int(row["id"]), limit=5)
            else:
                row["neighbors"] = []
        nr = row.get("next_review")
        row["due"] = bool(nr is not None and float(nr) <= t)
        if nr is not None:
            diff = max(0.0, float(nr) - t)
            row["review_in_h"] = round(diff / 3600.0, 1)
            row["review_in"] = human_gap(diff) if diff > 0 else ""
        else:
            row["review_in_h"] = None
            row["review_in"] = ""
        row["next_review_str"] = self.ts(nr)
        row["updated_str"] = self.ts(row.get("updated"))
        row["last_studied_str"] = self.ts(row.get("last_studied"))
        return row

    def _format_skill(self, sk):
        row = dict(sk)
        steps = row.get("steps")
        if isinstance(steps, str):
            try:
                parsed = json.loads(steps) if steps.strip() else []
                row["steps"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["steps"] = []
        elif not isinstance(steps, list):
            row["steps"] = []
        row["updated_str"] = self.ts(row.get("updated"))
        row["last_used_str"] = self.ts(row.get("last_used"))
        return row

    def _format_mental_model(self, mm):
        row = dict(mm)
        style = row.get("comm_style")
        if isinstance(style, str):
            try:
                parsed = json.loads(style) if style.strip() else {}
                row["comm_style"] = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                row["comm_style"] = {}
        elif not isinstance(style, dict):
            row["comm_style"] = {}
        ctx = row.get("shared_context")
        if isinstance(ctx, str):
            try:
                parsed = json.loads(ctx) if ctx.strip() else []
                row["shared_context"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["shared_context"] = []
        elif not isinstance(ctx, list):
            row["shared_context"] = []
        uid = row.get("user_id")
        row["name"] = self.ident.name(uid) if uid else ""
        row["updated_str"] = self.ts(row.get("updated"))
        row["mood_ts_str"] = self.ts(row.get("mood_ts"))
        return row

    def _format_hypothesis(self, h):
        row = dict(h)
        row["created_str"] = self.ts(row.get("created"))
        row["updated_str"] = self.ts(row.get("updated"))
        return row

    def _attach_skill_snapshot(self, snap, iid, now):
        empty_stats = {
            "total": 0, "due": 0, "with_gaps": 0,
            "avg_mastery": 0.0, "links": 0, "studied_today": 0,
        }
        if not iid:
            snap["concepts"] = []
            snap["learning_stats"] = empty_stats
            snap["skills"] = []
            snap["mental_models"] = []
            snap["hypotheses"] = []
            return snap

        learn = self._learning()
        raw_concepts = snap.get("concepts")
        if raw_concepts is None:
            raw_concepts = learn.list_all(iid, limit=40, now=now)
        snap["concepts"] = [self._format_concept(c, now=now) for c in raw_concepts]

        raw_stats = snap.get("learning_stats")
        if isinstance(raw_stats, dict) and "total" in raw_stats:
            stats = dict(empty_stats)
            stats.update(raw_stats)
            snap["learning_stats"] = stats
        else:
            snap["learning_stats"] = learn.stats(iid, now=now)

        raw_skills = snap.get("skills")
        if raw_skills is None:
            raw_skills = self._skills().list_all(iid, limit=40)
        snap["skills"] = [self._format_skill(sk) for sk in raw_skills]

        raw_models = snap.get("mental_models")
        if raw_models is None:
            raw_models = self._tom().list_all(iid, limit=20, now=now)
        snap["mental_models"] = [self._format_mental_model(mm) for mm in raw_models]

        raw_hyps = snap.get("hypotheses")
        if raw_hyps is None:
            raw_hyps = self._reasoning().list_all(iid, limit=30)
        snap["hypotheses"] = [self._format_hypothesis(h) for h in raw_hyps]
        return snap

    def _mind_summary(self, iid):
        cog = self._cognition()
        rec = getattr(self.mind, "recall", None)
        toggles = self._toggles()
        diag = rec.diagnostics(iid) if (iid and rec and callable(getattr(rec, "diagnostics", None))) else None
        last_th = None
        active_goals = 0
        active_beliefs = 0
        if iid:
            try:
                last_th = self.store.one(
                    "SELECT text, kind, ts FROM thoughts WHERE instance_id=? ORDER BY id DESC LIMIT 1", iid
                )
                active_goals = int(self.store.val(
                    "SELECT COUNT(*) FROM goals WHERE instance_id=? AND status='active'", iid
                ) or 0)
                active_beliefs = int(self.store.val(
                    "SELECT COUNT(*) FROM beliefs WHERE instance_id=? AND status='active'", iid
                ) or 0)
            except Exception:
                pass
        return {
            "available": cog is not None,
            "enabled": toggles["agi.enabled"],
            "active_goals": active_goals,
            "active_beliefs": active_beliefs,
            "last_thought": (last_th["text"][:140] if last_th and last_th.get("text") else ""),
            "last_thought_kind": (last_th.get("kind", "") if last_th else ""),
            "last_thought_ts": (self.ts(last_th.get("ts")) if last_th else ""),
            "toggles": toggles,
            "toggles_on": sum(1 for k in AGI_TOGGLES if toggles[k]),
            "toggles_total": len(AGI_TOGGLES),
            "recall_mode": diag["mode"] if diag else ("fts_only" if (rec and getattr(rec, "fts", False)) else "off"),
            "fts_enabled": bool(diag["fts_enabled"]) if diag else bool(rec and getattr(rec, "fts", False)),
            "embed_model": diag["embed_model"] if diag else "",
            "vec_indexed": diag["vec_indexed"] if diag else 0,
            "vec_total": diag["vec_total"] if diag else 0,
        }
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
            "mind": self._mind_summary(iid),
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
            return {"facts": [], "notes": [], "diary": [], "people": [], "bond_log": [], "loops": [], "fts": False, "recall": None}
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
        diary = self.store.all(
            "SELECT id, day, kind, text FROM diary WHERE instance_id=? AND kind IN ('day', 'episode') ORDER BY id DESC LIMIT 80",
            iid,
        )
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
        rec = getattr(self.mind, "recall", None)
        diag = rec.diagnostics(iid) if (rec and callable(getattr(rec, "diagnostics", None))) else None
        return {"facts": facts, "notes": notes, "diary": diary, "people": people, "bond_log": bond_log, "loops": loops,
                "fts": bool(rec and rec.fts), "recall": diag}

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
        """Что она помнит про … — гибридный поиск (FTS5 + векторы) с диагностикой."""
        text = str(q.get("q") or "").strip()
        iid = self.owner_instance()
        rec = getattr(self.mind, "recall", None)
        diag = rec.diagnostics(iid) if (iid and rec and callable(getattr(rec, "diagnostics", None))) else None
        if not (text and iid and rec):
            return {
                "facts": [], "messages": [], "events": [],
                "diary": [], "beliefs": [], "thoughts": [],
                "diagnostics": diag,
            }
        q_vec = None
        if callable(getattr(rec, "embed_query", None)):
            try:
                q_vec = await rec.embed_query(text)
            except Exception as e:
                log.warning("recall embed_query: %s", str(e)[:160])

        def _scores(row):
            return {
                "score": row.get("score", 0.0),
                "fts_score": row.get("fts_score", 0.0),
                "vec_score": row.get("vec_score", 0.0),
                "via": row.get("via", ""),
            }

        if callable(getattr(rec, "search_explained", None)):
            res = rec.search_explained(iid, text, limit=12, q_vec=q_vec)
            return {
                "facts": [{"text": f["text"], "kind": f.get("kind"), "importance": f.get("importance"), **_scores(f)}
                          for f in res.get("facts", [])],
                "messages": [{"role": m["role"], "text": (m.get("content") or "")[:300],
                              "ts": self.ts(m.get("ts")), **_scores(m)}
                             for m in res.get("messages", [])],
                "events": [{"text": e["text"], "ts": self.ts(e.get("ts")), **_scores(e)}
                           for e in res.get("events", [])],
                "diary": [{"day": d.get("day", ""), "kind": d.get("kind", "day"),
                           "text": (d.get("text") or "")[:300], **_scores(d)}
                          for d in res.get("diary", [])],
                "beliefs": [{"id": b.get("id"), "domain": b.get("domain", "general"),
                             "rule": b.get("rule", ""), "text": b.get("rule", ""),
                             "confidence": round(float(b.get("confidence", 0.6)), 3), **_scores(b)}
                            for b in res.get("beliefs", [])],
                "thoughts": [{"id": t.get("id"), "kind": t.get("kind", "bg"), "trigger": t.get("trigger", ""),
                              "text": (t.get("text") or "")[:300],
                              "salience": round(float(t.get("salience", 0.5)), 3),
                              "ts": self.ts(t.get("ts")), **_scores(t)}
                             for t in res.get("thoughts", [])],
                "diagnostics": res.get("diagnostics") or diag,
            }

        conv = self.owner_conv()
        facts = rec.search("facts", text, "t.instance_id=? AND t.replaced_by IS NULL", (iid,), limit=12, q_vec=q_vec)
        msgs = rec.search("messages", text, "t.conv_id=?", (conv["id"],), limit=8, q_vec=q_vec) if conv else []
        evs = rec.search("events", text, "t.instance_id=?", (iid,), limit=8, q_vec=q_vec)
        return {
            "facts": [{"text": f["text"], "kind": f.get("kind"), "importance": f.get("importance"), **_scores(f)} for f in facts],
            "messages": [{"role": m["role"], "text": m["content"][:300], "ts": self.ts(m["ts"]), **_scores(m)} for m in msgs],
            "events": [{"text": e["text"], "ts": self.ts(e["ts"]), **_scores(e)} for e in evs],
            "diary": [], "beliefs": [], "thoughts": [], "diagnostics": diag,
        }

    async def do_recall_reindex(self, b):
        iid = self.owner_instance()
        rec = getattr(self.mind, "recall", None)
        if not (iid and rec and callable(getattr(rec, "backfill", None))):
            return {"ok": False, "error": "индексация памяти недоступна", "indexed": 0, "diagnostics": None}
        limit = max(1, min(500, self.num(b.get("limit"), 100)))
        indexed = await rec.backfill(iid, limit=limit)
        diag = rec.diagnostics(iid) if callable(getattr(rec, "diagnostics", None)) else None
        return {"ok": True, "indexed": int(indexed or 0), "diagnostics": diag}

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
        mc = self.mind.platforms.get("minecraft")
        out["minecraft"] = mc.status_dict() if (mc is not None and callable(getattr(mc, "status_dict", None))) else None
        senses = getattr(self.mind, "senses", None)
        out["senses"] = {"vision": self.mind.llm.chain("vision")[0][0], "audio": self.mind.llm.chain("audio")[0][0],
                         "ffmpeg": bool(senses and senses.ffmpeg)} if senses else None
        return out

    # ---------- разум (когниция) ----------
    async def get_mind(self, q):
        iid = self.owner_instance()
        cog = self._cognition()
        rec = getattr(self.mind, "recall", None)
        diag = rec.diagnostics(iid) if (iid and rec and callable(getattr(rec, "diagnostics", None))) else None
        day_start = self.clock.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        llm_today = int(self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=?", day_start) or 0)
        llm_smart_today = int(self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=? AND role='smart'", day_start) or 0)
        llm_embed_today = int(self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=? AND role='embed'", day_start) or 0)
        llm_fail_today = int(self.store.val("SELECT COUNT(*) FROM llm_calls WHERE ts>=? AND ok=0", day_start) or 0)

        now_ts = float(self.clock.time())
        if cog is not None and iid:
            snap = cog.snapshot(iid)
            snap["available"] = True
            snap["workspace"] = self._format_workspace(snap.get("workspace"))
            snap["goals"] = [self._format_goal(g) for g in (snap.get("goals") or [])]
            snap["thoughts"] = [self._format_thought(th) for th in (snap.get("thoughts") or [])]
            snap["beliefs"] = [self._format_belief(b) for b in (snap.get("beliefs") or [])]
            snap["prediction_errors"] = [self._format_error(pe) for pe in (snap.get("prediction_errors") or [])]
            self._attach_skill_snapshot(snap, iid, now_ts)
            counters = dict(snap.get("counters") or {})
            cfg_now = snap.get("config") or get_mind_config(self.store)
            counters.setdefault("studied_today", snap["learning_stats"].get("studied_today", 0))
            counters.setdefault("max_study_day", cfg_now.get("agi.max_study_day", 3))
            counters.update({
                "llm_today": llm_today,
                "llm_smart_today": llm_smart_today,
                "llm_embed_today": llm_embed_today,
                "llm_fail_today": llm_fail_today,
            })
            snap["counters"] = counters
            snap["recall"] = diag
            return snap

        toggles = self._toggles()
        cfg = get_mind_config(self.store)
        base = {
            "available": False,
            "enabled": toggles["agi.enabled"],
            "t": now_ts,
            "workspace": [],
            "workspace_prompt": "",
            "goals": [],
            "thoughts": [],
            "beliefs": [],
            "prediction_errors": [],
            "toggles": toggles,
            "config": cfg,
            "bounds": {k: list(v) for k, v in MIND_CONFIG_BOUNDS.items()},
            "cognition_bias": {},
            "mc_active": None,
            "counters": {
                "thoughts_hour": 0,
                "max_thoughts_hour": cfg["agi.max_thoughts_hour"],
                "thoughts_today": 0,
                "dialogue_thoughts_today": 0,
                "active_goals": 0,
                "active_beliefs": 0,
                "unresolved_errors": 0,
                "searches_today": 0,
                "max_search_day": cfg["agi.max_search_day"],
                "workspace_items": 0,
                "studied_today": 0,
                "max_study_day": cfg["agi.max_study_day"],
                "llm_today": llm_today,
                "llm_smart_today": llm_smart_today,
                "llm_embed_today": llm_embed_today,
                "llm_fail_today": llm_fail_today,
            },
            "recall": diag,
        }
        self._attach_skill_snapshot(base, iid, now_ts)
        base["counters"]["studied_today"] = base["learning_stats"].get("studied_today", 0)
        return base

    async def do_mind_toggle(self, b):
        key = str(b.get("key") or "").strip()
        allowed = set(AGI_TOGGLES) | {"agi.enabled"}
        if key not in allowed:
            return self._json({"ok": False, "error": f"неизвестный тумблер: {key}"}, status=400)
        if "on" in b:
            on = bool(b.get("on"))
        elif "value" in b:
            v = b.get("value")
            on = str(v).strip().lower() not in ("0", "false", "no", "off", "") if isinstance(v, str) else bool(v)
        else:
            on = not is_agi_enabled(self.store, None if key == "agi.enabled" else key)
        self.store.set_setting(key, "1" if on else "0")
        return {"ok": True, "key": key, "on": on, "toggles": self._toggles()}

    async def do_mind_config(self, b):
        if "key" in b and "value" in b and set(b.keys()) <= {"key", "value"}:
            updates = {str(b["key"]): b["value"]}
        elif isinstance(b.get("config"), dict) and len(b) == 1:
            updates = b["config"]
        else:
            updates = b
        if not updates:
            return self._json({"ok": False, "error": "нет параметров для обновления"}, status=400)
        unknown = [str(k) for k in updates if k not in MIND_CONFIG_BOUNDS]
        if unknown:
            return self._json({"ok": False, "error": f"неизвестные параметры: {', '.join(unknown)}"}, status=400)
        clamped_map = {}
        for k, v in updates.items():
            clamped = clamp_mind_config(k, v)
            self.store.set_setting(k, str(clamped))
            clamped_map[k] = clamped
        return {
            "ok": True,
            "updated": clamped_map,
            "config": get_mind_config(self.store),
            "bounds": {k: list(v) for k, v in MIND_CONFIG_BOUNDS.items()},
        }

    async def do_think_now(self, b):
        iid = self.owner_instance()
        cog = self._cognition()
        if cog is None:
            return {"ok": False, "error": "когнитивный модуль не подключён"}
        if not iid:
            return {"ok": False, "error": "нет активного инстанса"}
        thought = await cog.think_once(iid, trigger="manual", force=True)
        ws = self._format_workspace(cog.workspace.snapshot(iid))
        if not thought:
            return {"ok": False, "error": "не удалось сгенерировать новую мысль (сбой модели или повтор)",
                    "thought": None, "workspace": ws}
        return {"ok": True, "thought": self._format_thought(thought), "workspace": ws}

    async def do_goal_add(self, b):
        iid = self.owner_instance()
        cog = self._cognition()
        if cog is None:
            return {"ok": False, "error": "когнитивный модуль не подключён"}
        if not iid:
            return {"ok": False, "error": "нет активного инстанса"}
        title = " ".join(str(b.get("title") or "").split()).strip()[:160]
        if not title:
            return self._json({"ok": False, "error": "нужно название цели"}, status=400)
        domain = str(b.get("domain") or "life").strip().lower()
        if domain not in GOAL_DOMAINS:
            return self._json({"ok": False, "error": f"неизвестная область цели: {domain}"}, status=400)
        prio_raw = b.get("priority", 2)
        if isinstance(prio_raw, bool):
            return self._json({"ok": False, "error": "приоритет должен быть числом 1..5"}, status=400)
        try:
            priority = max(1, min(5, int(prio_raw)))
        except (TypeError, ValueError):
            return self._json({"ok": False, "error": "приоритет должен быть числом 1..5"}, status=400)
        parent_id = None
        if b.get("parent_id") not in (None, ""):
            pid = self.num(b.get("parent_id"))
            if pid > 0:
                parent_id = pid
        due = None
        if b.get("due") not in (None, ""):
            try:
                due = float(b["due"])
            except (TypeError, ValueError):
                if getattr(self.mind, "memory", None):
                    due = self.mind.memory.parse_when(b.get("due"), self.clock.time())
        steps = b.get("steps") if isinstance(b.get("steps"), list) else None
        gid = cog.goals.add(
            iid,
            title=title,
            domain=domain,
            why=str(b.get("why") or "").strip()[:300],
            priority=priority,
            bias_act=str(b.get("bias_act") or "").strip()[:40],
            bias_project=str(b.get("bias_project") or "").strip()[:60],
            parent_id=parent_id,
            steps=steps,
            due=due,
        )
        row = self.store.one("SELECT * FROM goals WHERE id=? AND instance_id=?", gid, iid) if gid else None
        return {"ok": bool(gid), "id": gid, "goal": self._format_goal(row) if row else None}

    async def do_goal_set(self, b):
        iid = self.owner_instance()
        gid = self.num(b.get("id"))
        if not (iid and gid):
            return self._json({"ok": False, "error": "нужен id цели"}, status=400)
        row = self.store.one("SELECT * FROM goals WHERE id=? AND instance_id=?", gid, iid)
        if not row:
            return self._json({"ok": False, "error": "цель не найдена"}, status=404)
        status = row["status"]
        if b.get("status") is not None:
            st = str(b.get("status")).strip().lower()
            if st not in GOAL_STATUSES:
                return self._json({"ok": False, "error": f"неизвестный статус: {st}"}, status=400)
            status = st
        progress = None
        if "progress" in b and b["progress"] is not None:
            if isinstance(b["progress"], bool):
                return self._json({"ok": False, "error": "некорректный прогресс"}, status=400)
            try:
                progress = max(0.0, min(1.0, float(b["progress"])))
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректный прогресс"}, status=400)
        priority = None
        if "priority" in b and b["priority"] is not None:
            if isinstance(b["priority"], bool):
                return self._json({"ok": False, "error": "некорректный приоритет"}, status=400)
            try:
                priority = max(1, min(5, int(b["priority"])))
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректный приоритет"}, status=400)
        now = self.clock.time()
        if priority is not None:
            self.store.run("UPDATE goals SET priority=?, updated=? WHERE id=? AND instance_id=?",
                           priority, now, gid, iid)
        cog = self._cognition()
        if cog is not None:
            ok = cog.goals.set_status(iid, gid, status, progress=progress, now=now)
            if not ok:
                return self._json({"ok": False, "error": "не удалось обновить цель"}, status=400)
        else:
            new_prog = progress if progress is not None else (1.0 if status == "done" else float(row["progress"] or 0.0))
            completed = now if status == "done" else (None if status == "active" else row["completed"])
            self.store.run("UPDATE goals SET status=?, progress=?, completed=?, updated=? WHERE id=? AND instance_id=?",
                           status, new_prog, completed, now, gid, iid)
        updated = self.store.one("SELECT * FROM goals WHERE id=? AND instance_id=?", gid, iid)
        return {"ok": True, "goal": self._format_goal(updated) if updated else None}

    async def do_goal_delete(self, b):
        iid = self.owner_instance()
        gid = self.num(b.get("id"))
        if not (iid and gid):
            return self._json({"ok": False, "error": "нужен id цели"}, status=400)
        if not self.store.val("SELECT id FROM goals WHERE id=? AND instance_id=?", gid, iid):
            return self._json({"ok": False, "error": "цель не найдена"}, status=404)
        self.store.run("UPDATE goals SET parent_id=NULL WHERE parent_id=? AND instance_id=?", gid, iid)
        cog = self._cognition()
        if cog is not None:
            cog.goals.delete(iid, gid)
        else:
            self.store.run("DELETE FROM goals WHERE id=? AND instance_id=?", gid, iid)
        return {"ok": True, "id": gid}

    async def do_belief_add(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса"}
        rule = " ".join(str(b.get("rule") or b.get("text") or "").split()).strip()[:300]
        if not rule:
            return self._json({"ok": False, "error": "нужен текст убеждения"}, status=400)
        domain = str(b.get("domain") or "general").strip().lower() or "general"
        conf = clamp_confidence(b.get("confidence", 0.6))
        cog = self._cognition()
        if cog is not None:
            bid = cog.beliefs.add_or_reinforce(iid, domain, rule, confidence=conf)
        else:
            now = self.clock.time()
            bid = self.store.run(
                "INSERT INTO beliefs(instance_id, domain, about_user_id, rule, confidence, evidence, errors, status, replaced_by, created, updated, last_used) "
                "VALUES(?,?,NULL,?,?,1,0,'active',NULL,?,?,0)",
                iid, domain[:32], rule, conf, now, now,
            )
        row = self.store.one("SELECT * FROM beliefs WHERE id=? AND instance_id=?", bid, iid) if bid else None
        return {"ok": bool(bid), "id": bid, "belief": self._format_belief(row) if row else None}

    async def do_belief_set(self, b):
        iid = self.owner_instance()
        bid = self.num(b.get("id"))
        if not (iid and bid):
            return self._json({"ok": False, "error": "нужен id убеждения"}, status=400)
        row = self.store.one("SELECT * FROM beliefs WHERE id=? AND instance_id=?", bid, iid)
        if not row:
            return self._json({"ok": False, "error": "убеждение не найдено"}, status=404)
        target_conf = float(row["confidence"])
        if "confidence" in b and b["confidence"] is not None:
            if isinstance(b["confidence"], bool):
                return self._json({"ok": False, "error": "некорректная уверенность"}, status=400)
            try:
                target_conf = float(b["confidence"])
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректная уверенность"}, status=400)
        elif "delta" in b and b["delta"] is not None:
            if isinstance(b["delta"], bool):
                return self._json({"ok": False, "error": "некорректное смещение"}, status=400)
            try:
                target_conf = float(row["confidence"]) + float(b["delta"])
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректное смещение"}, status=400)
        conf = clamp_confidence(target_conf)
        status = None
        if "status" in b and b["status"] is not None:
            st = str(b["status"]).strip().lower()
            if st not in BELIEF_STATUSES:
                return self._json({"ok": False, "error": f"неизвестный статус убеждения: {st}"}, status=400)
            status = st
        cog = self._cognition()
        if cog is not None:
            ok = cog.beliefs.set_confidence(iid, bid, conf, status=status)
            if not ok:
                return self._json({"ok": False, "error": "не удалось обновить убеждение (возможно, дубль активного правила)"}, status=400)
        else:
            new_status = status or row["status"]
            replaced_by = None if new_status == "active" else row["replaced_by"]
            self.store.run(
                "UPDATE beliefs SET confidence=?, status=?, replaced_by=?, updated=? WHERE id=? AND instance_id=?",
                conf, new_status, replaced_by, self.clock.time(), bid, iid,
            )
        updated = self.store.one("SELECT * FROM beliefs WHERE id=? AND instance_id=?", bid, iid)
        return {"ok": True, "belief": self._format_belief(updated) if updated else None}

    async def do_belief_delete(self, b):
        iid = self.owner_instance()
        bid = self.num(b.get("id"))
        if not (iid and bid):
            return self._json({"ok": False, "error": "нужен id убеждения"}, status=400)
        if not self.store.val("SELECT id FROM beliefs WHERE id=? AND instance_id=?", bid, iid):
            return self._json({"ok": False, "error": "убеждение не найдено"}, status=404)
        self.store.run("UPDATE prediction_errors SET lesson_id=NULL WHERE lesson_id=? AND instance_id=?", bid, iid)
        self.store.run("UPDATE beliefs SET replaced_by=NULL WHERE replaced_by=? AND instance_id=?", bid, iid)
        self.store.run("DELETE FROM embeddings WHERE src_table='beliefs' AND src_id=? AND instance_id=?", bid, iid)
        cog = self._cognition()
        if cog is not None:
            cog.beliefs.delete(iid, bid)
        else:
            self.store.run("DELETE FROM beliefs WHERE id=? AND instance_id=?", bid, iid)
        return {"ok": True, "id": bid}

    async def do_study_now(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "result": None}
        topic = " ".join(str(b.get("topic") or "").split()).strip()[:120] or None
        eng = self._learning()
        res = await eng.study_step(iid, self.mind, topic=topic, force=True)
        if not res:
            return {
                "ok": False,
                "error": "не удалось провести учебную сессию (нет темы для изучения или сбой модели)",
                "result": None,
            }
        return {"ok": True, "result": res}

    async def do_concept_add(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса"}
        name = " ".join(str(b.get("name") or "").split()).strip()[:120]
        if not name:
            return self._json({"ok": False, "error": "нужно название понятия"}, status=400)
        domain = str(b.get("domain") or "general").strip().lower() or "general"
        summary = str(b.get("summary") or "").strip()[:800]
        raw_gaps = b.get("gaps")
        raw_gap = b.get("gap")
        if raw_gaps is not None and raw_gap is not None:
            gaps_arg = (list(raw_gaps) if isinstance(raw_gaps, list) else [raw_gaps]) + (
                list(raw_gap) if isinstance(raw_gap, list) else [raw_gap]
            )
        else:
            gaps_arg = raw_gaps if raw_gaps is not None else raw_gap
        eng = self._learning()
        cid = eng.learn_concept(iid, name, summary=summary, domain=domain, gaps=gaps_arg, source="manual")
        if not cid:
            return self._json({"ok": False, "error": "некорректное название понятия"}, status=400)
        row = self.store.one("SELECT * FROM concepts WHERE id=? AND instance_id=?", cid, iid)
        now_ts = float(self.clock.time())
        concept = self._format_concept(eng._enrich(row, now_ts), now=now_ts) if row else None
        return {"ok": True, "id": cid, "concept": concept}

    async def do_concept_delete(self, b):
        iid = self.owner_instance()
        cid = self.num(b.get("id"))
        if not (iid and cid):
            return self._json({"ok": False, "error": "нужен id понятия"}, status=400)
        if not self.store.val("SELECT id FROM concepts WHERE id=? AND instance_id=?", cid, iid):
            return self._json({"ok": False, "error": "понятие не найдено"}, status=404)
        self.store.run("UPDATE hypotheses SET concept_id=NULL WHERE concept_id=? AND instance_id=?", cid, iid)
        self.store.run("DELETE FROM concept_links WHERE (src_id=? OR dst_id=?) AND instance_id=?", cid, cid, iid)
        self._learning().delete(iid, cid)
        return {"ok": True, "id": cid}

    async def do_skill_delete(self, b):
        iid = self.owner_instance()
        sid = self.num(b.get("id"))
        if not (iid and sid):
            return self._json({"ok": False, "error": "нужен id навыка"}, status=400)
        if not self.store.val("SELECT id FROM skills WHERE id=? AND instance_id=?", sid, iid):
            return self._json({"ok": False, "error": "навык не найден"}, status=404)
        self.store.run("UPDATE skills SET parent_skill_id=NULL WHERE parent_skill_id=? AND instance_id=?", sid, iid)
        self._skills().delete(iid, sid)
        return {"ok": True, "id": sid}

    async def do_hypothesis_eval(self, b):
        iid = self.owner_instance()
        hid = self.num(b.get("id"))
        if not (iid and hid):
            return self._json({"ok": False, "error": "нужен id гипотезы"}, status=400)
        if "confirmed" not in b or b["confirmed"] is None:
            return self._json({"ok": False, "error": "нужно поле confirmed (true/false)"}, status=400)
        raw_conf = b["confirmed"]
        if isinstance(raw_conf, bool):
            confirmed = raw_conf
        elif isinstance(raw_conf, (int, float)):
            confirmed = bool(raw_conf)
        elif isinstance(raw_conf, str) and raw_conf.strip().lower() in ("1", "true", "yes", "on", "0", "false", "no", "off"):
            confirmed = raw_conf.strip().lower() in ("1", "true", "yes", "on")
        else:
            return self._json({"ok": False, "error": "некорректное значение confirmed"}, status=400)
        if not self.store.val("SELECT id FROM hypotheses WHERE id=? AND instance_id=?", hid, iid):
            return self._json({"ok": False, "error": "гипотеза не найдена"}, status=404)
        note = str(b.get("note") or b.get("actual_note") or "").strip()[:240]
        cog = self._cognition()
        beliefs = getattr(cog, "beliefs", None) if cog is not None else None
        metacog = getattr(cog, "metacog", None) if cog is not None else None
        if beliefs is None:
            beliefs = BeliefStore(self.store, self.clock)
        if metacog is None:
            ws = getattr(cog, "workspace", None) if cog is not None else None
            metacog = Metacognition(self.store, self.clock, workspace=ws, beliefs=beliefs)
        res = self._reasoning().evaluate(
            iid, hid, confirmed, actual_note=note, beliefs=beliefs, metacog=metacog
        )
        if res is None:
            return self._json({"ok": False, "error": "гипотеза не найдена"}, status=404)
        return {
            "ok": True,
            "hypothesis": self._format_hypothesis(res),
            "promoted_belief_id": res.get("promoted_belief_id"),
            "prediction_error_id": res.get("prediction_error_id"),
        }

    async def do_hypothesis_delete(self, b):
        iid = self.owner_instance()
        hid = self.num(b.get("id"))
        if not (iid and hid):
            return self._json({"ok": False, "error": "нужен id гипотезы"}, status=400)
        if not self.store.val("SELECT id FROM hypotheses WHERE id=? AND instance_id=?", hid, iid):
            return self._json({"ok": False, "error": "гипотеза не найдена"}, status=404)
        self._reasoning().delete(iid, hid)
        return {"ok": True, "id": hid}

    async def do_mc_action(self, b):
        mc = self.mind.platforms.get("minecraft")
        if mc is None:
            return {"ok": False, "error": "платформа Minecraft не подключена"}
        action = str(b.get("action") or b.get("op") or "").strip().lower()
        cog = self._cognition()
        planner = getattr(cog, "mc_planner", None) if cog is not None else None
        status_fn = getattr(mc, "status_dict", None)

        if action in ("stop", "abort"):
            if planner is not None and callable(getattr(planner, "abort", None)):
                planner.abort("panel_stop")
            if callable(getattr(mc, "cancel_skill", None)):
                await mc.cancel_skill()
            if callable(getattr(mc, "can_deliver", None)) and mc.can_deliver() and callable(getattr(mc, "exec_action", None)):
                await mc.exec_action({"cmd": "stop"})
            return {"ok": True, "action": "stop", "minecraft": status_fn() if callable(status_fn) else None}

        if action == "goal":
            goal_text = str(b.get("goal") or b.get("text") or "").strip()[:300]
            if not goal_text:
                return self._json({"ok": False, "error": "укажи цель для Minecraft"}, status=400)
            if planner is None or not callable(getattr(planner, "run_goal", None)):
                return {"ok": False, "error": "планировщик Minecraft не активен"}
            if not getattr(mc, "in_world", False) or (callable(getattr(mc, "can_deliver", None)) and not mc.can_deliver()):
                return {"ok": False, "error": "бот сейчас не в мире Minecraft"}
            if getattr(mc, "_handling_event", False):
                return {"ok": False, "error": "сейчас обрабатывается событие Minecraft"}
            if not is_agi_enabled(self.store, "agi.mc_autonomy"):
                return {"ok": False, "error": "автономность Minecraft выключена (agi.mc_autonomy)"}
            if callable(getattr(planner, "active_state", None)) and planner.active_state():
                return {"ok": False, "error": "уже выполняется другой план Minecraft"}
            iid = self.owner_instance()
            if not iid:
                return {"ok": False, "error": "нет активного инстанса"}
            cid = mc._owner_mc_conv() if callable(getattr(mc, "_owner_mc_conv", None)) else None
            if not cid:
                conv = self.owner_conv()
                cid = conv["id"] if conv else 0
            self.mind.spawn(planner.run_goal(cid, iid, goal_text))
            return {"ok": True, "action": "goal", "started": True, "goal": goal_text,
                    "minecraft": status_fn() if callable(status_fn) else None}

        if action == "skill":
            skill_name = str(b.get("skill") or b.get("name") or "").strip().lower()
            if not skill_name or (MC_SKILLS and skill_name not in MC_SKILLS):
                return self._json({"ok": False, "error": f"неизвестный навык Minecraft: {skill_name}"}, status=400)
            if not callable(getattr(mc, "send_skill", None)):
                return {"ok": False, "error": "навыки Minecraft недоступны"}
            if not getattr(mc, "in_world", False) or (callable(getattr(mc, "can_deliver", None)) and not mc.can_deliver()):
                return {"ok": False, "error": "бот сейчас не в мире Minecraft"}
            params = b.get("params") if isinstance(b.get("params"), dict) else {}
            try:
                timeout = max(1.0, min(60.0, float(b.get("timeout", 25.0))))
            except (TypeError, ValueError):
                timeout = 25.0
            res = await mc.send_skill(skill_name, params=params, timeout=timeout)
            return {"ok": bool(isinstance(res, dict) and res.get("ok")), "action": "skill", "result": res,
                    "minecraft": status_fn() if callable(status_fn) else None}

        return self._json({"ok": False, "error": "неизвестное действие Minecraft (stop|abort|goal|skill)"}, status=400)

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
        raw = str(b.get("chain") or "")
        parts = [p.strip() for p in raw.replace("\n", ",").split(",") if p.strip()]
        value = ", ".join(parts)
        self.store.set_setting(f"model.{role}", value or None)
        for attr in ("no_json_mode", "no_embed", "no_embed_dim"):
            cache = getattr(self.llm, attr, None)
            if isinstance(cache, set):
                cache.clear()
        return await self.get_models({})

    async def do_model_test(self, b):
        role = str(b.get("role") or "chat")
        if role not in ROLES:
            return self._json({"ok": False, "text": f"неизвестная роль: {role}", "secs": 0}, status=400)
        t0 = time.time()
        try:
            if role == "embed":
                chain = self.llm.chain("embed")
                if not chain:
                    note = "Локальный фоллбек (MODEL_EMBED не задан)"
                    return {
                        "ok": True,
                        "mode": "local",
                        "note": note,
                        "text": note,
                        "dim": 256,
                        "secs": round(time.time() - t0, 2),
                    }
                if not callable(getattr(self.llm, "embed", None)):
                    return {"ok": False, "mode": "api", "text": "метод embed не поддерживается шлюзом",
                            "secs": round(time.time() - t0, 2)}
                res = await self.llm.embed(["проверка"])
                secs = round(time.time() - t0, 2)
                if not res or not isinstance(res, (tuple, list)) or len(res) < 2 or not res[1] or not res[1][0]:
                    return {"ok": False, "mode": "api",
                            "text": "не удалось получить эмбеддинг от /embeddings", "secs": secs}
                model_id, vecs = res[0], res[1]
                dim = len(vecs[0])
                return {
                    "ok": True,
                    "mode": "api",
                    "model": model_id,
                    "dim": dim,
                    "text": f"{model_id}: вектор dim={dim}",
                    "secs": secs,
                }
            if role == "tts":
                audio = await self.llm.speak("проверка")
                return {"ok": bool(audio), "text": f"синтезировано {len(audio)} байт", "secs": round(time.time() - t0, 1)}
            text = await self.llm.chat(role, [{"role": "user", "content": "Ответь одним словом: «работаю»."}],
                                       max_tokens=60, temperature=0)
            return {"ok": True, "text": text[:100], "secs": round(time.time() - t0, 1)}
        except Exception as e:
            return {"ok": False, "text": str(e)[:300], "secs": round(time.time() - t0, 1)}

    async def get_model_list(self, q):
        prov = str(q.get("provider") or "main").strip().lower() or "main"
        try:
            models = await self.llm.list_models(prov)
            return {"provider": prov, "models": models, "count": len(models)}
        except Exception as e:
            return {"provider": prov, "models": [], "count": 0, "error": str(e)[:200]}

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
