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
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from aiohttp import web

from .. import config
from ..benchmark import (
    SUITES as BENCHMARK_SUITES,
    _validate_report_filename,
    list_saved_reports,
    load_saved_report,
    run_benchmark,
)
from ..cognition.affect import AffectiveMemory
from ..cognition.beliefs import BeliefStore, VALID_STATUSES as BELIEF_STATUSES, clamp_confidence
from ..cognition.calibration import DEFAULT_PARAMS as STYLE_DEFAULT_PARAMS, StyleCalibrator
from ..cognition.contracts import (
    AGI_TOGGLES,
    MIND_CONFIG_BOUNDS,
    clamp_mind_config,
    get_mind_config,
    is_agi_enabled,
)
from ..cognition.creativity import CreativeStudio
from ..cognition.diagnostics import SelfDiagnostics
from ..cognition.epistemic import EpistemicVigilance
from ..cognition.event_bus import CognitiveEventBus
from ..cognition.goals import VALID_DOMAINS as GOAL_DOMAINS, VALID_STATUSES as GOAL_STATUSES
from ..cognition.ingestion import DocumentIngestor
from ..cognition.learning import LearningEngine, effective_mastery
from ..cognition.metacog import Metacognition
from ..cognition.narrative import NarrativeIdentity
from ..cognition.prospective import ProspectiveMemory, VALID_KINDS as PROSPECTIVE_KINDS
from ..cognition.reasoning import ReasoningEngine
from ..cognition.research import DeepResearcher
from ..cognition.sandbox import SafeSandbox
from ..cognition.skills_lib import SkillLibrary
from ..cognition.social_graph import SocialGraph
from ..cognition.tom import TheoryOfMind
from ..cognition.tool_registry import ToolRegistry
from ..cognition.vault import ObsidianVaultSync
from ..desktop import DesktopVision
from ..llm import ROLES
from ..repeats import content as content_stems, norm as norm_text
from ..scenarios import ROOT as SCENARIOS_ROOT, load as load_scenarios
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
        self._bench_job = None
        self._bench_task = None
        self._bench_cancel = False
        self._bench_llm_factory = None
        self._bench_reports_dir = None
        self._fallback_desktop = None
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
        self._bench_cancel = True
        task = getattr(self, "_bench_task", None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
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

    def _affect(self):
        cog = self._cognition()
        eng = getattr(cog, "affect", None) if cog is not None else None
        return eng if eng is not None else AffectiveMemory(self.store, self.clock)

    def _narrative(self):
        cog = self._cognition()
        eng = getattr(cog, "narrative", None) if cog is not None else None
        return eng if eng is not None else NarrativeIdentity(self.store, self.clock)

    def _epistemic(self):
        cog = self._cognition()
        eng = getattr(cog, "epistemic", None) if cog is not None else None
        return eng if eng is not None else EpistemicVigilance(self.store, self.clock)

    def _creative(self):
        cog = self._cognition()
        if cog is not None:
            eng = getattr(cog, "creative", None) or getattr(cog, "creativity", None)
            if eng is not None:
                return eng
        ws = getattr(cog, "workspace", None) if cog is not None else None
        return CreativeStudio(self.store, self.clock, workspace=ws)

    def _sandbox(self):
        cog = self._cognition()
        eng = getattr(cog, "sandbox", None) if cog is not None else None
        return eng if eng is not None else SafeSandbox()

    def _social(self):
        cog = self._cognition()
        if cog is not None:
            eng = getattr(cog, "social_graph", None) or getattr(cog, "social", None)
            if eng is not None:
                return eng
        return SocialGraph(self.store, self.clock, ident=self.ident)

    def _diagnostics(self):
        cog = self._cognition()
        if cog is not None:
            eng = getattr(cog, "diagnostics", None) or getattr(cog, "diag", None)
            if eng is not None:
                return eng
        return SelfDiagnostics(self.store, self.clock)

    def _event_bus(self):
        cog = self._cognition()
        eng = getattr(cog, "event_bus", None) if cog is not None else None
        return eng if eng is not None else CognitiveEventBus(self.store, self.clock)

    def _research(self):
        cog = self._cognition()
        if cog is not None:
            eng = getattr(cog, "research", None) or getattr(cog, "deep_research", None)
            if eng is not None:
                return eng
        ws = getattr(cog, "workspace", None) if cog is not None else None
        bus = getattr(cog, "event_bus", None) if cog is not None else None
        return DeepResearcher(
            self.store,
            self.clock,
            workspace=ws,
            learning=self._learning(),
            epistemic=self._epistemic(),
            event_bus=bus,
        )

    def _prospective(self):
        cog = self._cognition()
        eng = getattr(cog, "prospective", None) if cog is not None else None
        return eng if eng is not None else ProspectiveMemory(self.store, self.clock)

    def _calibration(self):
        cog = self._cognition()
        eng = getattr(cog, "calibration", None) if cog is not None else None
        if eng is not None:
            return eng
        bus = getattr(cog, "event_bus", None) if cog is not None else None
        return StyleCalibrator(self.store, self.clock, event_bus=bus)

    def _ingestion(self):
        cog = self._cognition()
        eng = getattr(cog, "ingestion", None) if cog is not None else None
        if eng is not None:
            return eng
        bus = getattr(cog, "event_bus", None) if cog is not None else None
        return DocumentIngestor(
            self.store,
            self.clock,
            learning=self._learning(),
            epistemic=self._epistemic(),
            sandbox=self._sandbox(),
            event_bus=bus,
        )

    def _vault(self):
        cog = self._cognition()
        eng = getattr(cog, "vault", None) if cog is not None else None
        return eng if eng is not None else ObsidianVaultSync(self.store, self.clock)

    def _tools(self):
        cog = self._cognition()
        if cog is not None:
            eng = getattr(cog, "tools", None) or getattr(cog, "tool_registry", None)
            if eng is not None:
                return eng
        reg = getattr(self, "_fallback_tools", None)
        if reg is None or reg.store is not self.store:
            reg = ToolRegistry(self.store, self.clock, mind=self.mind)
            reg.register_builtin_tools(self.mind)
            self._fallback_tools = reg
        if cog is not None and getattr(cog, "event_bus", None) is not None:
            reg.event_bus = cog.event_bus
        return reg

    def _desktop(self):
        eng = getattr(self.mind, "desktop", None)
        if eng is not None:
            return eng
        cog = self._cognition()
        ws = getattr(cog, "workspace", None) if cog is not None else None
        fb = getattr(self, "_fallback_desktop", None)
        if fb is None or fb.store is not self.store:
            fb = DesktopVision(self.store, self.clock, llm=self.llm, workspace=ws)
            self._fallback_desktop = fb
        elif fb.workspace is None and ws is not None:
            fb.workspace = ws
        return fb

    def _desktop_status(self, iid):
        desk = self._desktop()
        st = dict(desk.status(iid))
        st["last_ts_str"] = self.ts(st.get("last_ts")) if st.get("last_ts") else ""
        st["blocklist_custom"] = str(self.store.setting("desktop.blocklist") or "")
        return st

    def _bench_world(self):
        w = getattr(config, "WORLD", "pur01") or "pur01"
        if (SCENARIOS_ROOT / "scenarios" / f"{w}.yaml").is_file():
            return w
        return "pur01"

    def _bench_suites(self):
        w = self._bench_world()
        out = {}
        for s in BENCHMARK_SUITES:
            try:
                out[s] = len(load_scenarios(world=w, suite=s))
            except Exception:
                out[s] = 0
        return out

    @staticmethod
    def _bench_report_summary(rep):
        if not isinstance(rep, dict):
            return None
        return {
            "name": rep.get("name", ""),
            "created_at": rep.get("created_at", ""),
            "suite": rep.get("suite", ""),
            "repeat": int(rep.get("repeat") or 1),
            "models": list(rep.get("models") or []),
            "judge_model": rep.get("judge_model"),
            "cancelled": bool(rep.get("cancelled")),
            "completed_steps": int(rep.get("completed_steps") or 0),
            "total_steps": int(rep.get("total_steps") or 0),
            "scenarios_count": int(rep.get("scenarios_count") or 0),
            "leaderboard": list(rep.get("leaderboard") or []),
            "recommendations": rep.get("recommendations") or {},
            "matrix": list(rep.get("matrix") or []),
        }

    def _bench_job_view(self):
        job = self._bench_job
        if not isinstance(job, dict):
            return {
                "running": False,
                "cancelling": False,
                "cancelled": False,
                "suite": "quick",
                "models": [],
                "judge_model": None,
                "repeat": 1,
                "done": 0,
                "total": 0,
                "current_model": "",
                "current_scenario": "",
                "started_at": None,
                "finished_at": None,
                "error": "",
                "report_name": "",
                "report": None,
            }
        return dict(job)

    def _toggles(self):
        toggles = {"agi.enabled": is_agi_enabled(self.store)}
        for k in AGI_TOGGLES:
            toggles[k] = is_agi_enabled(self.store, k)
        toggles["agi.desktop_vision"] = self._desktop().is_enabled()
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

    def _format_affect(self, tag, now=None):
        t = float(now) if now is not None else float(self.clock.time())
        row = dict(tag)
        row["valence"] = round(max(-1.0, min(1.0, float(row.get("valence") or 0.0))), 4)
        row["arousal"] = round(max(0.0, min(1.0, float(row.get("arousal") or 0.2))), 4)
        row["strength"] = round(max(0.0, min(1.0, float(row.get("strength") or 0.5))), 4)
        if row.get("effective_strength") is None:
            row["effective_strength"] = self._affect()._effective_strength(row, t)
        else:
            row["effective_strength"] = round(max(0.0, min(1.0, float(row["effective_strength"]))), 4)
        row["hits"] = int(row.get("hits") or 1)
        row["updated_str"] = self.ts(row.get("updated"))
        return row

    def _format_chapter(self, ch):
        row = dict(ch)
        themes = row.get("themes")
        if isinstance(themes, str):
            try:
                parsed = json.loads(themes) if themes.strip() else []
                row["themes"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["themes"] = []
        elif not isinstance(themes, list):
            row["themes"] = []
        row["mood_avg"] = round(max(-1.0, min(1.0, float(row.get("mood_avg") or 0.0))), 4)
        row["period_start_str"] = self.ts(row.get("period_start"))
        row["period_end_str"] = self.ts(row.get("period_end"))
        row["created_str"] = self.ts(row.get("created"))
        return row

    def _format_interest(self, it, now=None):
        t = float(now) if now is not None else float(self.clock.time())
        row = dict(it)
        row["weight"] = round(max(0.0, min(1.0, float(row.get("weight") or 0.5))), 4)
        if row.get("effective_weight") is None:
            row["effective_weight"] = self._narrative()._effective_interest_weight(row, t)
        else:
            row["effective_weight"] = round(max(0.0, min(1.0, float(row["effective_weight"]))), 4)
        row["last_engaged_str"] = self.ts(row.get("last_engaged"))
        row["created_str"] = self.ts(row.get("created"))
        return row

    def _format_claim(self, cl):
        row = dict(cl)
        row["reliability"] = round(max(0.0, min(1.0, float(row.get("reliability") or 0.5))), 4)
        row["created_str"] = self.ts(row.get("created"))
        row["updated_str"] = self.ts(row.get("updated"))
        return row

    def _format_creative(self, p):
        row = dict(p)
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
        row["completed_str"] = self.ts(row.get("completed"))
        return row

    def _format_diag(self, d):
        if not isinstance(d, dict):
            return None
        row = dict(d)
        pm = row.get("problem_models")
        if isinstance(pm, str):
            try:
                parsed = json.loads(pm) if pm.strip() else []
                row["problem_models"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["problem_models"] = []
        elif not isinstance(pm, list):
            row["problem_models"] = []
        row["ts_str"] = self.ts(row.get("ts"))
        return row

    def _format_social_graph(self, sg):
        if not isinstance(sg, dict):
            return {"edges": [], "profiles": []}
        raw_edges = list(sg.get("edges") or [])
        raw_profiles = list(sg.get("profiles") or [])
        cids = {int(x["conv_id"]) for x in raw_edges + raw_profiles if x.get("conv_id") is not None}
        titles = {}
        if cids:
            marks = ",".join("?" * len(cids))
            for r in self.store.all(f"SELECT id, title FROM convs WHERE id IN ({marks})", *sorted(cids)):
                titles[int(r["id"])] = r["title"] or f"Чат #{r['id']}"
        edges = []
        for e in raw_edges:
            row = dict(e)
            cid = int(row.get("conv_id") or 0)
            row["conv_title"] = titles.get(cid, f"Чат #{cid}" if cid else "")
            row["updated_str"] = self.ts(row.get("updated"))
            edges.append(row)
        profiles = []
        for p in raw_profiles:
            row = dict(p)
            cid = int(row.get("conv_id") or 0)
            row["conv_title"] = titles.get(cid, f"Чат #{cid}" if cid else "")
            row["updated_str"] = self.ts(row.get("updated"))
            profiles.append(row)
        return {"edges": edges, "profiles": profiles}

    def _format_bus_event(self, ev):
        row = dict(ev)
        hb = row.get("handled_by")
        if isinstance(hb, str):
            try:
                parsed = json.loads(hb) if hb.strip() else []
                row["handled_by"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["handled_by"] = []
        elif not isinstance(hb, list):
            row["handled_by"] = []
        pl = row.get("payload")
        if isinstance(pl, str):
            try:
                parsed = json.loads(pl) if pl.strip() else {}
                row["payload"] = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                row["payload"] = {}
        elif not isinstance(pl, dict):
            row["payload"] = {}
        row["ts_str"] = self.ts(row.get("ts"))
        return row

    def _format_research(self, s):
        row = dict(s)
        for fld in ("queries", "sources", "gaps_left", "concepts_created"):
            val = row.get(fld)
            if isinstance(val, str):
                try:
                    parsed = json.loads(val) if val.strip() else []
                    row[fld] = parsed if isinstance(parsed, list) else []
                except ValueError:
                    row[fld] = []
            elif not isinstance(val, list):
                row[fld] = []
        row["hops"] = int(row.get("hops") or 0)
        row["created_str"] = self.ts(row.get("created"))
        row["updated_str"] = self.ts(row.get("updated"))
        row["completed_str"] = self.ts(row.get("completed"))
        return row

    def _format_prospective(self, item, now=None):
        t = float(now) if now is not None else float(self.clock.time())
        row = dict(item)
        sched = row.get("schedule")
        if isinstance(sched, str):
            try:
                parsed = json.loads(sched) if sched.strip() else {}
                row["schedule"] = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                row["schedule"] = {}
        elif not isinstance(sched, dict):
            row["schedule"] = {}
        row["confidence"] = round(max(0.0, min(1.0, float(row.get("confidence") or 0.6))), 4)
        nd = row.get("next_due")
        row["next_due_str"] = self.ts(nd) if nd else ""
        if nd is not None:
            diff = float(nd) - t
            row["due_in"] = human_gap(diff) if diff > 0 else "сейчас"
        else:
            row["due_in"] = ""
        row["last_triggered_str"] = self.ts(row.get("last_triggered"))
        row["created_str"] = self.ts(row.get("created"))
        row["updated_str"] = self.ts(row.get("updated"))
        return row

    def _format_calibration(self, cal):
        if not isinstance(cal, dict):
            return None
        row = dict(cal)
        for fld in ("params", "metrics"):
            val = row.get(fld)
            if isinstance(val, str):
                try:
                    parsed = json.loads(val) if val.strip() else {}
                    row[fld] = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    row[fld] = {}
            elif not isinstance(val, dict):
                row[fld] = {}
        row["version"] = int(row.get("version") or 0)
        row["active"] = int(row.get("active") or 0)
        row["created_str"] = self.ts(row.get("created"))
        return row

    def _format_ingested_doc(self, doc):
        row = dict(doc)
        ce = row.get("concepts_extracted")
        if isinstance(ce, str):
            try:
                parsed = json.loads(ce) if ce.strip() else []
                row["concepts_extracted"] = parsed if isinstance(parsed, list) else []
            except ValueError:
                row["concepts_extracted"] = []
        elif not isinstance(ce, list):
            row["concepts_extracted"] = []
        row["chunks_count"] = int(row.get("chunks_count") or 0)
        row["ts_str"] = self.ts(row.get("ts"))
        return row

    def _format_vault_status(self, st):
        if not isinstance(st, dict):
            return {
                "ok": False,
                "enabled": is_agi_enabled(self.store, "agi.vault"),
                "dir": str(getattr(config, "AGI_VAULT_DIR", "data/vault")),
                "exists": False,
                "tracked_files": 0,
                "disk_files": 0,
                "modified_on_disk": 0,
                "missing_on_disk": 0,
                "last_synced": 0.0,
                "last_synced_str": "",
            }
        row = dict(st)
        row["last_synced_str"] = self.ts(row.get("last_synced"))
        return row

    def _format_tool(self, tool):
        row = dict(tool)
        row["enabled"] = bool(row.get("enabled"))
        row["require_confirm"] = bool(row.get("require_confirm"))
        row["calls_count"] = int(row.get("calls_count") or 0)
        row["last_called_str"] = self.ts(row.get("last_called"))
        return row

    def _attach_deep_snapshot(self, snap, iid, now):
        empty_bus_stats = {
            "instance_id": int(iid or 0),
            "total": 0,
            "by_type": {},
            "by_source": {},
            "subscribers": {},
            "subscribers_count": 0,
            "last_ts": None,
            "last_ts_str": "",
        }
        default_cal_cur = {
            "id": 0,
            "instance_id": int(iid or 0),
            "version": 0,
            "params": dict(STYLE_DEFAULT_PARAMS),
            "metrics": {},
            "changelog": "",
            "active": 1,
            "created": 0.0,
            "created_str": "",
        }
        if not iid:
            snap["event_bus"] = {"recent": [], "stats": empty_bus_stats}
            snap["research"] = {"sessions": []}
            snap["prospective"] = {"items": []}
            snap["calibration"] = {"current": default_cal_cur, "history": []}
            snap["ingested_docs"] = {"docs": []}
            snap["vault"] = self._format_vault_status(None)
            snap["tools"] = [self._format_tool(t) for t in self._tools().list_tools(None)]
            return snap

        # 1. Event Bus (recent + stats)
        eb = self._event_bus()
        raw_eb = snap.get("event_bus")
        if isinstance(raw_eb, dict) and "recent" in raw_eb and "stats" in raw_eb:
            eb_recent = raw_eb.get("recent") or []
            eb_stats = dict(raw_eb.get("stats") or {})
        else:
            eb_recent = eb.recent(iid, limit=25)
            eb_stats = eb.stats(iid)
        eb_stats["last_ts_str"] = self.ts(eb_stats.get("last_ts"))
        snap["event_bus"] = {
            "recent": [self._format_bus_event(x) for x in eb_recent if isinstance(x, dict)],
            "stats": eb_stats,
        }

        # 2. Deep Research (sessions)
        raw_res = snap.get("research")
        if isinstance(raw_res, dict) and isinstance(raw_res.get("sessions"), list):
            res_sessions = raw_res["sessions"]
        elif isinstance(raw_res, list):
            res_sessions = raw_res
        else:
            res_sessions = self._research().list_sessions(iid, limit=15)
        snap["research"] = {
            "sessions": [self._format_research(s) for s in res_sessions if isinstance(s, dict)],
        }

        # 3. Prospective Memory (items)
        raw_prosp = snap.get("prospective")
        if isinstance(raw_prosp, dict) and isinstance(raw_prosp.get("items"), list):
            prosp_items = raw_prosp["items"]
        elif isinstance(raw_prosp, list):
            prosp_items = raw_prosp
        else:
            prosp_items = self._prospective().list_all(iid, include_inactive=False, limit=30)
        snap["prospective"] = {
            "items": [self._format_prospective(it, now=now) for it in prosp_items if isinstance(it, dict)],
        }

        # 4. Style Calibration (current + history)
        cal = self._calibration()
        raw_cal = snap.get("calibration")
        if isinstance(raw_cal, dict) and "current" in raw_cal and "history" in raw_cal:
            cal_cur = raw_cal.get("current") or default_cal_cur
            cal_hist = raw_cal.get("history") or []
        else:
            cal_cur = cal.current(iid)
            cal_hist = cal.history(iid, limit=10)
        snap["calibration"] = {
            "current": self._format_calibration(cal_cur) or default_cal_cur,
            "history": [self._format_calibration(h) for h in cal_hist if isinstance(h, dict)],
        }

        # 5. Ingested Documents (docs)
        raw_docs = snap.get("ingested_docs")
        if isinstance(raw_docs, dict) and isinstance(raw_docs.get("docs"), list):
            docs_list = raw_docs["docs"]
        elif isinstance(raw_docs, list):
            docs_list = raw_docs
        else:
            docs_list = self._ingestion().list_docs(iid, limit=20)
        snap["ingested_docs"] = {
            "docs": [self._format_ingested_doc(d) for d in docs_list if isinstance(d, dict)],
        }

        # 6. Obsidian Vault (status)
        raw_vault = snap.get("vault")
        if isinstance(raw_vault, dict) and "dir" in raw_vault:
            vault_st = raw_vault
        elif isinstance(raw_vault, dict) and isinstance(raw_vault.get("status"), dict):
            vault_st = raw_vault["status"]
        else:
            try:
                vault_st = self._vault().status(iid)
            except Exception:
                vault_st = None
        snap["vault"] = self._format_vault_status(vault_st)

        # 7. Tool Registry (list_tools)
        raw_tools = snap.get("tools")
        if isinstance(raw_tools, list):
            tools_list = raw_tools
        elif isinstance(raw_tools, dict) and isinstance(raw_tools.get("tools"), list):
            tools_list = raw_tools["tools"]
        else:
            tools_list = self._tools().list_tools(iid)
        snap["tools"] = [self._format_tool(t) for t in tools_list if isinstance(t, dict)]
        return snap

    def _attach_advanced_snapshot(self, snap, iid, now):
        if not iid:
            snap["affective_tags"] = []
            snap["chapters"] = []
            snap["interests"] = []
            snap["epistemic_claims"] = []
            snap["creative_projects"] = []
            snap["social_graph"] = {"edges": [], "profiles": []}
            snap["diagnostics"] = {"latest": None, "timeline": []}
            snap["budget_scale"] = 1.0
            return snap

        raw_affect = snap.get("affective_tags")
        if raw_affect is None:
            raw_affect = self._affect().list_all(iid, limit=30)
        snap["affective_tags"] = [self._format_affect(a, now=now) for a in raw_affect]

        raw_chapters = snap.get("chapters")
        if raw_chapters is None:
            raw_chapters = self._narrative().list_chapters(iid, limit=12)
        snap["chapters"] = [self._format_chapter(ch) for ch in raw_chapters]

        raw_interests = snap.get("interests")
        if raw_interests is None:
            raw_interests = self._narrative().top_interests(iid, limit=15, now=now)
        snap["interests"] = [self._format_interest(it, now=now) for it in raw_interests]

        raw_claims = snap.get("epistemic_claims")
        if raw_claims is None:
            raw_claims = self._epistemic().list_all(iid, limit=30)
        snap["epistemic_claims"] = [self._format_claim(cl) for cl in raw_claims]

        raw_creative = snap.get("creative_projects")
        if raw_creative is None:
            raw_creative = self._creative().list_all(iid, limit=20)
        snap["creative_projects"] = [self._format_creative(p) for p in raw_creative]

        raw_social = snap.get("social_graph")
        if not isinstance(raw_social, dict) or "edges" not in raw_social:
            raw_social = self._social().snapshot(iid)
        snap["social_graph"] = self._format_social_graph(raw_social)

        diag_eng = self._diagnostics()
        raw_diag = snap.get("diagnostics")
        if isinstance(raw_diag, dict) and "timeline" in raw_diag:
            latest_d = raw_diag.get("latest")
            tl_d = raw_diag.get("timeline") or []
        else:
            latest_d = diag_eng.latest(iid)
            tl_d = diag_eng.timeline(iid, days=7)
        snap["diagnostics"] = {
            "latest": self._format_diag(latest_d) if latest_d else None,
            "timeline": [self._format_diag(x) for x in tl_d if isinstance(x, dict)],
        }

        raw_scale = snap.get("budget_scale")
        if isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool):
            snap["budget_scale"] = round(max(0.25, min(1.0, float(raw_scale))), 4)
        else:
            snap["budget_scale"] = diag_eng.current_budget_scale(iid)
        return snap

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
        out["desktop"] = self._desktop_status(iid)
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
            self._attach_advanced_snapshot(snap, iid, now_ts)
            self._attach_deep_snapshot(snap, iid, now_ts)
            counters = dict(snap.get("counters") or {})
            cfg_now = snap.get("config") or get_mind_config(self.store)
            counters.setdefault("studied_today", snap["learning_stats"].get("studied_today", 0))
            counters.setdefault("max_study_day", cfg_now.get("agi.max_study_day", 3))
            counters.setdefault("creative_today", self._creative().creative_count_today(iid, now_ts))
            counters.setdefault("max_creative_day", cfg_now.get("agi.max_creative_day", 2))
            counters.setdefault("research_today", self._research().research_count_today(iid, now_ts))
            counters.setdefault("max_research_day", cfg_now.get("agi.max_research_day", 2))
            counters.update({
                "llm_today": llm_today,
                "llm_smart_today": llm_smart_today,
                "llm_embed_today": llm_embed_today,
                "llm_fail_today": llm_fail_today,
            })
            snap["counters"] = counters
            snap_toggles = dict(snap.get("toggles") or self._toggles())
            snap_toggles["agi.desktop_vision"] = self._desktop().is_enabled()
            snap["toggles"] = snap_toggles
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
                "creative_today": self._creative().creative_count_today(iid, now_ts) if iid else 0,
                "max_creative_day": cfg["agi.max_creative_day"],
                "research_today": self._research().research_count_today(iid, now_ts) if iid else 0,
                "max_research_day": cfg["agi.max_research_day"],
                "llm_today": llm_today,
                "llm_smart_today": llm_smart_today,
                "llm_embed_today": llm_embed_today,
                "llm_fail_today": llm_fail_today,
            },
            "recall": diag,
        }
        self._attach_skill_snapshot(base, iid, now_ts)
        self._attach_advanced_snapshot(base, iid, now_ts)
        self._attach_deep_snapshot(base, iid, now_ts)
        base["counters"]["studied_today"] = base["learning_stats"].get("studied_today", 0)
        return base

    async def get_mind_graph(self, q):
        """Граф знаний (понятия, убеждения, гипотезы, интересы, аффект) и 7-дневный ряд диагностики."""
        iid = self.owner_instance()
        empty_counts = {"concept": 0, "belief": 0, "hypothesis": 0, "interest": 0, "affect": 0}
        if not iid:
            return {
                "nodes": [],
                "edges": [],
                "timeline": [],
                "latest": None,
                "budget_scale": 1.0,
                "counts": empty_counts,
            }

        now_ts = float(self.clock.time())
        nodes = []
        node_ids = set()
        counts = dict(empty_counts)

        def _trunc(txt, lim=44):
            s = " ".join(str(txt or "").split()).strip()
            return (s[: lim - 1].rstrip() + "…") if len(s) > lim else s

        def _unit(v, default=0.5):
            try:
                return round(max(0.0, min(1.0, float(v))), 4)
            except (TypeError, ValueError):
                return default

        # 1. Понятия (до 22 узлов)
        concept_rows = self._learning().list_all(iid, limit=22, now=now_ts)
        concept_index = []  # (node_id, raw_id, norm_name, name_stems, all_stems)
        for raw_c in concept_rows:
            c = self._format_concept(raw_c, now=now_ts)
            nid = f"concept:{c['id']}"
            eff = _unit(c.get("effective_mastery", c.get("mastery", 0.2)), 0.2)
            nodes.append({
                "id": nid,
                "kind": "concept",
                "label": _trunc(c["name"], 36),
                "domain": c.get("domain") or "general",
                "score": eff,
                "detail": c.get("summary") or "",
                "gaps": list(c.get("gaps") or []),
                "meta": {
                    "raw_id": int(c["id"]),
                    "full_label": c["name"],
                    "mastery": _unit(c.get("mastery", eff), eff),
                    "reps": int(c.get("reps") or 0),
                    "lapses": int(c.get("lapses") or 0),
                    "ease": round(float(c.get("ease") or 2.5), 2),
                    "due": bool(c.get("due")),
                    "review_in": c.get("review_in") or "",
                    "last_studied_str": c.get("last_studied_str") or "",
                },
            })
            node_ids.add(nid)
            counts["concept"] += 1
            cnorm = norm_text(c["name"]) or str(c.get("norm_name") or "").strip().lower()
            nstems = set(content_stems(c["name"]))
            astems = set(content_stems(f"{c['name']} {c.get('summary') or ''}"[:260]))
            concept_index.append((nid, int(c["id"]), cnorm, nstems, astems))

        # 2. Активные убеждения (до 12 узлов)
        belief_rows = self.store.all(
            "SELECT * FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
            "ORDER BY confidence DESC, updated DESC, id DESC LIMIT 12",
            iid,
        )
        belief_nodes_meta = []
        for raw_b in belief_rows:
            b = self._format_belief(raw_b)
            nid = f"belief:{b['id']}"
            nodes.append({
                "id": nid,
                "kind": "belief",
                "label": _trunc(b["rule"], 40),
                "domain": b.get("domain") or "general",
                "score": _unit(b.get("confidence", 0.6), 0.6),
                "detail": b["rule"],
                "meta": {
                    "raw_id": int(b["id"]),
                    "status": b.get("status") or "active",
                    "evidence": int(b.get("evidence") or 1),
                    "errors": int(b.get("errors") or 0),
                    "about": b.get("about") or "",
                    "updated_str": b.get("updated_str") or "",
                },
            })
            node_ids.add(nid)
            counts["belief"] += 1
            belief_nodes_meta.append((nid, norm_text(b["rule"]), _unit(b.get("confidence", 0.6), 0.6)))

        # 3. Гипотезы (до 10 узлов)
        hyp_rows = self.store.all(
            "SELECT * FROM hypotheses WHERE instance_id=? "
            "ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'confirmed' THEN 1 WHEN 'refuted' THEN 2 ELSE 3 END, "
            "confidence DESC, updated DESC, id DESC LIMIT 10",
            iid,
        )
        hyp_links = []
        for raw_h in hyp_rows:
            h = self._format_hypothesis(raw_h)
            nid = f"hypothesis:{h['id']}"
            sc = _unit(h.get("confidence", 0.5), 0.5)
            nodes.append({
                "id": nid,
                "kind": "hypothesis",
                "label": _trunc(h["statement"], 40),
                "domain": h.get("domain") or "general",
                "score": sc,
                "detail": h["statement"],
                "meta": {
                    "raw_id": int(h["id"]),
                    "status": h.get("status") or "open",
                    "prediction": h.get("prediction") or "",
                    "evidence_for": int(h.get("evidence_for") or 0),
                    "evidence_against": int(h.get("evidence_against") or 0),
                    "concept_id": h.get("concept_id"),
                    "updated_str": h.get("updated_str") or "",
                },
            })
            node_ids.add(nid)
            counts["hypothesis"] += 1
            if h.get("concept_id") is not None:
                hyp_links.append((nid, f"concept:{int(h['concept_id'])}", h.get("status") or "open", sc))

        # 4. Интересы (до 8 узлов)
        interest_rows = [self._format_interest(it, now=now_ts) for it in self._narrative().top_interests(iid, limit=8, now=now_ts)]
        interest_match_meta = []
        for it in interest_rows:
            nid = f"interest:{it['id']}"
            sc = _unit(it.get("effective_weight", it.get("weight", 0.5)), 0.5)
            nodes.append({
                "id": nid,
                "kind": "interest",
                "label": _trunc(it["topic"], 34),
                "domain": it.get("origin") or "chat",
                "score": sc,
                "detail": f"Интерес «{it['topic']}» (источник: {it.get('origin') or 'chat'})",
                "meta": {
                    "raw_id": int(it["id"]),
                    "full_label": it["topic"],
                    "origin": it.get("origin") or "chat",
                    "weight": _unit(it.get("weight", sc), sc),
                    "last_engaged_str": it.get("last_engaged_str") or "",
                },
            })
            node_ids.add(nid)
            counts["interest"] += 1
            inorm = norm_text(it["topic"]) or str(it.get("norm_topic") or "").strip().lower()
            istems = set(content_stems(it["topic"]))
            interest_match_meta.append((nid, it["topic"], inorm, istems, sc))

        # 5. Аффективные маркеры (до 8 узлов; итого жёсткий кап <= 60)
        affect_rows = [self._format_affect(a, now=now_ts) for a in self._affect().list_all(iid, limit=8)]
        affect_match_meta = []
        for af in affect_rows:
            nid = f"affect:{af['id']}"
            lbl = af.get("label") or af.get("target_key") or ""
            sc = _unit(af.get("effective_strength", af.get("strength", 0.5)), 0.5)
            val = round(max(-1.0, min(1.0, float(af.get("valence") or 0.0))), 4)
            nodes.append({
                "id": nid,
                "kind": "affect",
                "label": _trunc(lbl, 34),
                "domain": af.get("target_type") or "topic",
                "score": sc,
                "valence": val,
                "detail": af.get("note") or f"Эмоциональный маркер ({af.get('target_type') or 'topic'}: {af.get('target_key') or ''})",
                "meta": {
                    "raw_id": int(af["id"]),
                    "full_label": lbl,
                    "target_type": af.get("target_type") or "topic",
                    "target_key": af.get("target_key") or "",
                    "arousal": _unit(af.get("arousal", 0.2), 0.2),
                    "hits": int(af.get("hits") or 1),
                    "updated_str": af.get("updated_str") or "",
                },
            })
            node_ids.add(nid)
            counts["affect"] += 1
            ak = norm_text(af.get("target_key") or "")
            al = norm_text(lbl)
            astems = set(content_stems(f"{af.get('target_key') or ''} {lbl}"))
            affect_match_meta.append((nid, af.get("target_type") or "", str(af.get("target_key") or ""), ak, al, astems, af.get("note") or "", sc))

        # 6. Рёбра графа
        edges = []
        seen_edges = set()

        def _add_edge(src, dst, relation, note="", strength=0.6):
            if src == dst or src not in node_ids or dst not in node_ids:
                return
            key = (src, dst, relation)
            if key in seen_edges:
                return
            seen_edges.add(key)
            edges.append({
                "source": src,
                "target": dst,
                "relation": relation,
                "note": str(note or "")[:120],
                "strength": round(max(0.1, min(1.0, float(strength or 0.6))), 3),
            })

        # 6a. concept_links
        link_rows = self.store.all(
            "SELECT src_id, dst_id, relation, note, strength FROM concept_links "
            "WHERE instance_id=? ORDER BY strength DESC, id DESC LIMIT 120",
            iid,
        )
        for lk in link_rows:
            _add_edge(
                f"concept:{int(lk['src_id'])}",
                f"concept:{int(lk['dst_id'])}",
                str(lk.get("relation") or "related"),
                lk.get("note") or "",
                lk.get("strength") or 0.6,
            )

        # 6b. hypotheses.concept_id -> concept
        for h_nid, c_nid, h_st, h_sc in hyp_links:
            _add_edge(h_nid, c_nid, "tests", h_st, h_sc)

        def _concept_match_score(key_norms, item_stems, cnorm, nstems, astems):
            best = 0.0
            for kn in key_norms:
                if not kn or not cnorm or len(kn) < 3 or len(cnorm) < 3:
                    continue
                if kn == cnorm:
                    best = max(best, 1.0)
                elif len(kn) >= 4 and len(cnorm) >= 4 and (kn in cnorm or cnorm in kn):
                    best = max(best, 0.85)
            if item_stems and nstems:
                ov_n = len(item_stems & nstems)
                if ov_n > 0:
                    best = max(best, 0.72 + 0.2 * (ov_n / max(1, len(nstems))))
            if best == 0.0 and item_stems and astems:
                ov_a = len(item_stems & astems)
                if ov_a >= 2 or (ov_a == 1 and len(item_stems) == 1 and len(nstems) <= 2):
                    best = max(best, 0.55)
            return best

        # 6c. interests -> concepts
        for i_nid, topic, inorm, istems, isc in interest_match_meta:
            hits = []
            for c_nid, _cid, cnorm, nstems, astems in concept_index:
                ms = _concept_match_score((inorm,), istems, cnorm, nstems, astems)
                if ms > 0.0:
                    hits.append((ms, c_nid))
            hits.sort(key=lambda x: -x[0])
            for ms, c_nid in hits[:2]:
                _add_edge(i_nid, c_nid, "interest", topic, max(isc, ms * 0.8))

        # 6d. affective_tags -> concepts
        for a_nid, ttype, raw_tkey, ak, al, astems_tag, anote, asc in affect_match_meta:
            if ttype == "concept" and raw_tkey.strip().isdigit():
                direct_cid = f"concept:{int(raw_tkey.strip())}"
                if direct_cid in node_ids:
                    _add_edge(a_nid, direct_cid, "affect", anote, max(asc, 0.8))
                    continue
            hits = []
            for c_nid, _cid, cnorm, nstems, astems in concept_index:
                ms = _concept_match_score((ak, al), astems_tag, cnorm, nstems, astems)
                if ms > 0.0:
                    hits.append((ms, c_nid))
            hits.sort(key=lambda x: -x[0])
            for ms, c_nid in hits[:2]:
                _add_edge(a_nid, c_nid, "affect", anote, max(asc, ms * 0.8))

        # 6e. beliefs -> concepts (высокоточное совпадение полного названия понятия в правиле убеждения)
        for b_nid, bnorm, bsc in belief_nodes_meta:
            if not bnorm:
                continue
            for c_nid, _cid, cnorm, _nstems, _astems in concept_index:
                if len(cnorm) >= 4 and cnorm in bnorm:
                    _add_edge(b_nid, c_nid, "belief", "", bsc)
                    break

        # 7. 7-дневный ряд самодиагностики
        diag_eng = self._diagnostics()
        raw_tl = diag_eng.timeline(iid, days=7)
        timeline = [
            {
                "day": d.get("day") or "",
                "avg_mood_v": d.get("avg_mood_v", 0.0),
                "avg_mood_a": d.get("avg_mood_a", 0.3),
                "pred_errors": d.get("pred_errors", 0),
                "llm_calls": d.get("llm_calls", 0),
                "llm_fail_rate": d.get("llm_fail_rate", 0.0),
                "budget_scale": d.get("budget_scale", 1.0),
                "audit_errors": d.get("audit_errors", 0),
                "audit_oddities": d.get("audit_oddities", 0),
                "skill_success_rate": d.get("skill_success_rate", 0.0),
                "problem_models": list(d.get("problem_models") or []),
                "summary": d.get("summary") or "",
            }
            for d in raw_tl
        ]
        latest_diag = diag_eng.latest(iid)
        return {
            "nodes": nodes[:60],
            "edges": edges,
            "timeline": timeline,
            "latest": self._format_diag(latest_diag) if latest_diag else None,
            "budget_scale": diag_eng.current_budget_scale(iid),
            "counts": counts,
        }

    async def do_mind_toggle(self, b):
        key = str(b.get("key") or "").strip()
        allowed = set(AGI_TOGGLES) | {"agi.enabled", "agi.desktop_vision"}
        if key not in allowed:
            return self._json({"ok": False, "error": f"неизвестный тумблер: {key}"}, status=400)
        if "on" in b:
            on = bool(b.get("on"))
        elif "value" in b:
            v = b.get("value")
            on = str(v).strip().lower() not in ("0", "false", "no", "off", "") if isinstance(v, str) else bool(v)
        else:
            if key == "agi.desktop_vision":
                on = not self._desktop().is_enabled()
            else:
                on = not is_agi_enabled(self.store, None if key == "agi.enabled" else key)
        if key == "agi.desktop_vision":
            self._desktop().set_enabled(on)
        else:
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

    # ---------- расширенные когнитивные навыки (Wave 3) ----------
    async def do_calc(self, b):
        if not is_agi_enabled(self.store, "agi.sandbox"):
            return {
                "ok": False,
                "result": "",
                "output": "",
                "error": "песочница расчётов выключена (agi.sandbox)",
                "steps": 0,
            }
        raw_code = b.get("code")
        if not isinstance(raw_code, str) or not raw_code.strip():
            return self._json(
                {"ok": False, "result": "", "output": "", "error": "нужен код для вычисления", "steps": 0},
                status=400,
            )
        try:
            timeout = max(0.05, min(2.0, float(b.get("timeout", 0.5))))
        except (TypeError, ValueError):
            timeout = 0.5
        res = await asyncio.to_thread(self._sandbox().run, raw_code, timeout)
        return {
            "ok": bool(res.get("ok")),
            "result": str(res.get("result") or ""),
            "output": str(res.get("output") or ""),
            "error": str(res.get("error") or ""),
            "steps": int(res.get("steps") or 0),
        }

    async def do_chapter_now(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "chapter": None}
        ch = await self._narrative().consolidate_chapter(iid, self.mind, force=True)
        if not ch:
            return {
                "ok": False,
                "error": "не удалось собрать главу (нет модели или недостаточно материала)",
                "chapter": None,
            }
        return {"ok": True, "chapter": self._format_chapter(ch)}

    async def do_creative_step(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "project": None}
        creative = self._creative()
        pid = None
        created_new = False

        if b.get("id") not in (None, ""):
            pid = self.num(b.get("id"))
            if pid <= 0:
                return self._json({"ok": False, "error": "некорректный id проекта"}, status=400)
            row = self.store.one(
                "SELECT id, status FROM creative_projects WHERE id=? AND instance_id=?",
                pid, iid,
            )
            if not row:
                return self._json({"ok": False, "error": "проект не найден"}, status=404)
            if row["status"] in ("done", "abandoned"):
                return self._json({"ok": False, "error": "проект уже завершён"}, status=400)
        elif str(b.get("title") or "").strip():
            title = " ".join(str(b.get("title") or "").split()).strip()[:160]
            kind = str(b.get("kind") or "note").strip().lower()
            inspiration = str(b.get("inspiration") or "").strip()[:300]
            steps = b.get("steps") if isinstance(b.get("steps"), list) else None
            pid = creative.create(iid, title, kind=kind, inspiration=inspiration, steps=steps)
            if not pid:
                return self._json({"ok": False, "error": "некорректное название проекта"}, status=400)
            created_new = True

        res = await creative.advance_project(iid, self.mind, project_id=pid, force=True)
        if res is not None:
            return {
                "ok": True,
                "id": int(res["id"]),
                "project": self._format_creative(res),
                "advanced": True,
            }
        if created_new and pid:
            proj = creative.get(iid, pid)
            return {
                "ok": True,
                "id": int(pid),
                "project": self._format_creative(proj) if proj else None,
                "advanced": False,
            }
        return {
            "ok": False,
            "error": "не удалось выполнить творческий шаг (сбой модели или нет активной модели)",
            "project": None,
        }

    async def do_creative_delete(self, b):
        iid = self.owner_instance()
        pid = self.num(b.get("id"))
        if not (iid and pid):
            return self._json({"ok": False, "error": "нужен id проекта"}, status=400)
        if not self.store.val("SELECT id FROM creative_projects WHERE id=? AND instance_id=?", pid, iid):
            return self._json({"ok": False, "error": "проект не найден"}, status=404)
        self.store.run(
            "DELETE FROM workspace_items WHERE instance_id=? AND slot='creative' AND key=?",
            iid, f"proj:{pid}",
        )
        self._creative().delete(iid, pid)
        return {"ok": True, "id": pid}

    async def do_fact_check(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "claim": None}
        if b.get("id") not in (None, ""):
            cid = self.num(b.get("id"))
            if cid <= 0:
                return self._json({"ok": False, "error": "нужен id или текст утверждения"}, status=400)
            if not self.store.val("SELECT id FROM epistemic_claims WHERE id=? AND instance_id=?", cid, iid):
                return self._json({"ok": False, "error": "утверждение не найдено"}, status=404)
            target = cid
        else:
            claim_text = " ".join(str(b.get("claim") or b.get("text") or "").split()).strip()[:360]
            if not claim_text:
                return self._json({"ok": False, "error": "нужен id или текст утверждения"}, status=400)
            target = claim_text
        search = getattr(self.mind, "search", None)
        llm = getattr(self.mind, "llm", self.llm)
        res = await self._epistemic().fact_check(iid, target, search=search, llm=llm)
        if not res or not res.get("id") or res.get("error"):
            err = (res or {}).get("error") or "не удалось проверить утверждение"
            status = 404 if err == "claim_not_found" else 400
            return self._json({"ok": False, "error": err, "claim": None}, status=status)
        return {"ok": True, "claim": self._format_claim(res)}

    async def do_claim_delete(self, b):
        iid = self.owner_instance()
        cid = self.num(b.get("id"))
        if not (iid and cid):
            return self._json({"ok": False, "error": "нужен id утверждения"}, status=400)
        if not self.store.val("SELECT id FROM epistemic_claims WHERE id=? AND instance_id=?", cid, iid):
            return self._json({"ok": False, "error": "утверждение не найдено"}, status=404)
        self._epistemic().delete(iid, cid)
        return {"ok": True, "id": cid}

    async def do_affect_delete(self, b):
        iid = self.owner_instance()
        aid = self.num(b.get("id"))
        if not (iid and aid):
            return self._json({"ok": False, "error": "нужен id маркера"}, status=400)
        if not self.store.val("SELECT id FROM affective_tags WHERE id=? AND instance_id=?", aid, iid):
            return self._json({"ok": False, "error": "маркер не найден"}, status=404)
        self._affect().delete(iid, aid)
        return {"ok": True, "id": aid}

    async def do_diag_run(self, b):
        iid = self.owner_instance()
        if not iid:
            return {
                "ok": False,
                "error": "нет активного инстанса",
                "latest": None,
                "timeline": [],
                "budget_scale": 1.0,
            }
        diag = self._diagnostics()
        latest = diag.run_daily(iid, self.mind)
        timeline = [self._format_diag(x) for x in diag.timeline(iid, days=7)]
        scale = diag.current_budget_scale(iid)
        return {
            "ok": True,
            "latest": self._format_diag(latest),
            "timeline": timeline,
            "budget_scale": scale,
        }

    # ---------- глубокие когнитивные системы (Deep AGI Wave 3) ----------
    @staticmethod
    def _parse_opt_bool(val):
        if val is None:
            return None
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        if isinstance(val, str):
            s = val.strip().lower()
            if s in ("1", "true", "yes", "on"):
                return True
            if s in ("0", "false", "no", "off"):
                return False
        raise ValueError("invalid boolean value")

    def _parse_prospective_when(self, kind, when_str):
        raw = str(when_str or "").strip()
        if not raw:
            return None
        if kind == "anniversary":
            m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
            if m:
                return {"month": int(m.group(2)), "day": int(m.group(3)), "origin_year": int(m.group(1))}
            m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?", raw)
            if m:
                sched = {"month": int(m.group(2)), "day": int(m.group(1))}
                if m.group(3):
                    sched["origin_year"] = int(m.group(3))
                return sched
            m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", raw)
            if m:
                return {"month": int(m.group(1)), "day": int(m.group(2))}
        mem = getattr(self.mind, "memory", None)
        if mem is not None and callable(getattr(mem, "parse_when", None)):
            due = mem.parse_when(raw, self.clock.time())
            if due:
                return {"due_ts": float(due)}
        m_iv = re.search(r"(\d+(?:\.\d+)?)\s*(?:d|дн|д\b)", raw.lower())
        if m_iv:
            return {"interval_days": float(m_iv.group(1))}
        return None

    async def do_research_now(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "session": None}
        topic = " ".join(str(b.get("topic") or "").split()).strip()[:200]
        if not topic:
            return self._json({"ok": False, "error": "нужна тема для исследования", "session": None}, status=400)
        max_hops = None
        if b.get("max_hops") not in (None, ""):
            raw_mh = b.get("max_hops")
            if isinstance(raw_mh, bool):
                return self._json({"ok": False, "error": "некорректное число шагов (max_hops)"}, status=400)
            try:
                max_hops = clamp_mind_config("agi.research_hops", int(raw_mh))
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректное число шагов (max_hops)"}, status=400)
        res = await self._research().investigate(iid, self.mind, topic, max_hops=max_hops, force=True)
        if not res:
            return {
                "ok": False,
                "error": "не удалось провести исследование (нет активной модели или сбой)",
                "session": None,
            }
        return {"ok": True, "session": self._format_research(res)}

    async def do_ingest(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "doc": None}
        url = str(b.get("url") or "").strip()
        text = str(b.get("text") or "").strip()
        if not url and not text:
            return self._json(
                {"ok": False, "error": "нужна ссылка (url) или текст (text)", "doc": None},
                status=400,
            )
        ing = self._ingestion()
        if url:
            res = await ing.ingest_url(iid, url, mind=self.mind)
        else:
            title = " ".join(str(b.get("title") or "").split()).strip()[:140]
            source_type = str(b.get("source_type") or "text").strip().lower()[:32] or "text"
            source_ref = str(b.get("source_ref") or "panel").strip()[:300] or "panel"
            res = await ing.ingest_text(
                iid,
                text,
                title=title,
                source_type=source_type,
                source_ref=source_ref,
                mind=self.mind,
            )
        if not isinstance(res, dict) or not res.get("ok"):
            err = str((res or {}).get("error") or "не удалось усвоить материал")
            status = 400 if err.startswith(("ssrf_blocked", "empty_")) else 200
            return self._json({"ok": False, "error": err, "doc": None}, status=status)
        doc = self._format_ingested_doc(res)
        return {
            "ok": True,
            "id": int(doc.get("id") or 0),
            "dedup": bool(res.get("dedup")),
            "doc": doc,
        }

    async def do_prospective_add(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "item": None}
        title = " ".join(str(b.get("title") or "").split()).strip()[:180]
        if not title:
            return self._json({"ok": False, "error": "нужно название события или ритма", "item": None}, status=400)
        kind = str(b.get("kind") or "reminder").strip().lower()
        if kind not in PROSPECTIVE_KINDS:
            return self._json({"ok": False, "error": f"неизвестный тип: {kind}"}, status=400)
        schedule = b.get("schedule")
        if schedule is not None and not isinstance(schedule, dict):
            return self._json({"ok": False, "error": "schedule должен быть объектом"}, status=400)
        if not schedule and b.get("when"):
            parsed_sched = self._parse_prospective_when(kind, b.get("when"))
            if parsed_sched is None:
                return self._json(
                    {"ok": False, "error": "не удалось разобрать дату/расписание (формат ГГГГ-ММ-ДД или ДД.ММ)"},
                    status=400,
                )
            schedule = parsed_sched
        next_due = None
        if b.get("next_due") not in (None, ""):
            if isinstance(b["next_due"], bool):
                return self._json({"ok": False, "error": "некорректный next_due"}, status=400)
            try:
                next_due = float(b["next_due"])
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректный next_due"}, status=400)
        prosp = self._prospective()
        try:
            item_id = prosp.add_item(
                iid,
                title,
                kind=kind,
                schedule=schedule,
                source="panel",
                next_due=next_due,
            )
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)[:200]}, status=400)
        row = (
            self.store.one("SELECT * FROM prospective_items WHERE id=? AND instance_id=?", item_id, iid)
            if item_id
            else None
        )
        return {
            "ok": bool(item_id),
            "id": int(item_id or 0),
            "item": self._format_prospective(prosp._row_to_dict(row)) if row else None,
        }

    async def do_prospective_delete(self, b):
        iid = self.owner_instance()
        pid = self.num(b.get("id"))
        if not (iid and pid):
            return self._json({"ok": False, "error": "нужен id элемента"}, status=400)
        if not self.store.val("SELECT id FROM prospective_items WHERE id=? AND instance_id=?", pid, iid):
            return self._json({"ok": False, "error": "элемент не найден"}, status=404)
        self._prospective().delete(iid, pid)
        return {"ok": True, "id": pid}

    async def do_calibrate_now(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "calibration": None}
        cal = self._calibration()
        res = await cal.calibrate(iid, mind=self.mind, force=True)
        if not res:
            return {"ok": False, "error": "не удалось откалибровать стиль", "calibration": None}
        formatted = self._format_calibration(res)
        history = [self._format_calibration(h) for h in cal.history(iid, limit=10)]
        return {"ok": True, "calibration": formatted, "current": formatted, "history": history}

    async def do_calibrate_rollback(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "calibration": None}
        raw_ver = b.get("version") if "version" in b else b.get("to_version")
        to_version = None
        if raw_ver not in (None, ""):
            if isinstance(raw_ver, bool):
                return self._json({"ok": False, "error": "некорректный номер версии"}, status=400)
            try:
                to_version = int(raw_ver)
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректный номер версии"}, status=400)
            if to_version <= 0:
                return self._json({"ok": False, "error": "номер версии должен быть положительным"}, status=400)
        cal = self._calibration()
        res = cal.rollback(iid, to_version=to_version)
        if not res:
            return self._json(
                {"ok": False, "error": "нет подходящей версии для отката", "calibration": None},
                status=404,
            )
        formatted = self._format_calibration(res)
        history = [self._format_calibration(h) for h in cal.history(iid, limit=10)]
        return {"ok": True, "calibration": formatted, "current": formatted, "history": history}

    async def do_vault_sync(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса"}
        mode = str(b.get("mode") or "sync").strip().lower()
        if mode not in ("sync", "export", "import"):
            return self._json(
                {"ok": False, "error": f"неизвестный режим синхронизации: {mode}"},
                status=400,
            )
        raw_dir = b.get("dir") if "dir" in b else b.get("vault_dir")
        vault_dir = None
        if raw_dir not in (None, ""):
            if not isinstance(raw_dir, str):
                return self._json({"ok": False, "error": "некорректный путь vault"}, status=400)
            vault_dir = raw_dir.strip()
            parts = vault_dir.replace("\\", "/").split("/")
            if not vault_dir or "\x00" in vault_dir or ".." in Path(vault_dir).parts or ".." in parts:
                return self._json(
                    {"ok": False, "error": "небезопасный путь: path traversal запрещён"},
                    status=400,
                )
        v = self._vault()
        try:
            if mode == "export":
                res = v.export_vault(iid, vault_dir=vault_dir)
            elif mode == "import":
                res = v.import_vault(iid, vault_dir=vault_dir)
            else:
                res = v.sync(iid, vault_dir=vault_dir)
            st = v.status(iid, vault_dir=vault_dir)
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)[:200]}, status=400)
        out = dict(res)
        out["mode"] = mode
        out["status"] = self._format_vault_status(st)
        if out.get("disabled") and not out.get("error"):
            out["error"] = "синхронизация Obsidian Vault выключена (agi.vault)"
        return out

    async def do_tool_toggle(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "tool": None}
        name = str(b.get("name") or b.get("tool") or "").strip().lower()
        if not name:
            return self._json({"ok": False, "error": "нужно имя инструмента (name)"}, status=400)
        try:
            enabled = (
                self._parse_opt_bool(b["enabled"])
                if "enabled" in b
                else (self._parse_opt_bool(b["on"]) if "on" in b else None)
            )
            require_confirm = self._parse_opt_bool(b["require_confirm"]) if "require_confirm" in b else None
        except ValueError:
            return self._json({"ok": False, "error": "некорректное булево значение"}, status=400)
        tools = self._tools()
        if enabled is None and require_confirm is None:
            cur_tool = next((t for t in tools.list_tools(iid) if t["name"] == name), None)
            if cur_tool is None:
                return self._json({"ok": False, "error": f"инструмент не найден: {name}"}, status=404)
            enabled = not bool(cur_tool["enabled"])
        updated = tools.set_permission(iid, name, enabled=enabled, require_confirm=require_confirm)
        if not updated:
            return self._json({"ok": False, "error": f"инструмент не найден: {name}"}, status=404)
        return {
            "ok": True,
            "tool": self._format_tool(updated),
            "tools": [self._format_tool(t) for t in tools.list_tools(iid)],
        }

    async def do_tool_run(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "error": "нет активного инстанса", "result": None}
        name = str(b.get("name") or b.get("tool") or "").strip().lower()
        if not name:
            return self._json({"ok": False, "error": "нужно имя инструмента (name)"}, status=400)
        args = b.get("args")
        if args is None:
            args = {}
        elif not isinstance(args, dict):
            return self._json({"ok": False, "error": "args должен быть JSON-объектом"}, status=400)
        try:
            confirmed = bool(self._parse_opt_bool(b.get("confirmed", False)))
        except ValueError:
            return self._json({"ok": False, "error": "некорректное значение confirmed"}, status=400)
        res = await self._tools().execute(
            iid,
            name,
            args=args,
            confirmed=confirmed,
            mind=self.mind,
        )
        out = dict(res)
        out["tool"] = name
        if str(out.get("error") or "").startswith("unknown_tool:"):
            return self._json(out, status=404)
        return out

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

        if action == "chat_toggle":
            on = bool(b.get("on"))
            self.store.set_setting("mc.chat", "1" if on else "0")
            return {
                "ok": True,
                "action": "chat_toggle",
                "chat_enabled": on,
                "minecraft": status_fn() if callable(status_fn) else None,
            }

        return self._json({"ok": False, "error": "неизвестное действие Minecraft (stop|abort|goal|skill|chat_toggle)"}, status=400)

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

    # ---------- бенчмарк моделей (AGI) ----------
    async def get_benchmark(self, q):
        return {
            "suites": self._bench_suites(),
            "job": self._bench_job_view(),
            "reports": list_saved_reports(reports_dir=self._bench_reports_dir, limit=10),
        }

    async def get_benchmark_report(self, q):
        name = str(q.get("name") or "").strip()
        if not name or _validate_report_filename(name) is None:
            return self._json({"ok": False, "error": "некорректное имя отчёта"}, status=400)
        rep = load_saved_report(name, reports_dir=self._bench_reports_dir)
        if rep is None:
            return self._json({"ok": False, "error": "отчёт не найден"}, status=404)
        out = dict(rep)
        out["ok"] = True
        return out

    async def do_benchmark_run(self, b):
        if (self._bench_task is not None and not self._bench_task.done()) or (
            isinstance(self._bench_job, dict) and self._bench_job.get("running")
        ):
            return self._json(
                {"ok": False, "error": "бенчмарк уже выполняется", "job": self._bench_job_view()},
                status=409,
            )

        raw_models = b.get("models")
        if isinstance(raw_models, str):
            parts = re.split(r"[,\r\n]+", raw_models)
        elif isinstance(raw_models, (list, tuple)):
            parts = [str(x or "") for x in raw_models]
        else:
            parts = []

        models = []
        for p in parts:
            ms = " ".join(str(p).split()).strip()[:120]
            if ms and ms not in models:
                models.append(ms)
        if not models:
            return self._json({"ok": False, "error": "укажи хотя бы одну модель для бенчмарка"}, status=400)
        if len(models) > 8:
            return self._json({"ok": False, "error": "максимум 8 моделей за один запуск"}, status=400)

        suite = str(b.get("suite") or "quick").strip().lower()
        if suite not in BENCHMARK_SUITES:
            return self._json(
                {"ok": False, "error": f"неизвестный набор сценариев: {suite} ({', '.join(BENCHMARK_SUITES)})"},
                status=400,
            )

        judge_model = " ".join(str(b.get("judge_model") or "").split()).strip()[:120] or None

        raw_repeat = b.get("repeat", 1)
        if raw_repeat in (None, ""):
            repeat = 1
        elif isinstance(raw_repeat, bool):
            return self._json({"ok": False, "error": "repeat должен быть числом 1..3"}, status=400)
        else:
            try:
                repeat = max(1, min(3, int(raw_repeat)))
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "repeat должен быть числом 1..3"}, status=400)

        world = self._bench_world()
        try:
            scs_count = len(load_scenarios(world=world, suite=suite))
        except Exception:
            scs_count = 0
        total = len(models) * scs_count * repeat

        self._bench_cancel = False
        job = {
            "running": True,
            "cancelling": False,
            "cancelled": False,
            "suite": suite,
            "models": list(models),
            "judge_model": judge_model,
            "repeat": repeat,
            "done": 0,
            "total": total,
            "current_model": models[0],
            "current_scenario": "",
            "started_at": time.time(),
            "finished_at": None,
            "error": "",
            "report_name": "",
            "report": None,
        }
        self._bench_job = job

        async def _runner():
            def _progress(ev):
                job["done"] = int(ev.get("done") or 0)
                job["total"] = int(ev.get("total") or job["total"])
                job["current_model"] = str(ev.get("model") or "")
                job["current_scenario"] = str(ev.get("scenario_id") or "")

            def _is_cancelled():
                return bool(self._bench_cancel)

            try:
                rep = await run_benchmark(
                    models,
                    suite=suite,
                    world=world,
                    repeat=repeat,
                    judge_model=judge_model,
                    llm_factory=self._bench_llm_factory,
                    progress_cb=_progress,
                    cancel_check=_is_cancelled,
                    save_dir=self._bench_reports_dir,
                )
                job["done"] = int(rep.get("completed_steps") or job["done"])
                job["total"] = int(rep.get("total_steps") or job["total"])
                job["cancelled"] = bool(rep.get("cancelled"))
                job["report_name"] = str(rep.get("name") or "")
                job["report"] = self._bench_report_summary(rep)
            except asyncio.CancelledError:
                job["cancelled"] = True
                job["error"] = "отменено"
            except Exception as e:
                log.exception("пульт: ошибка фонового бенчмарка")
                job["error"] = str(e)[:300]
            finally:
                job["running"] = False
                job["cancelling"] = False
                job["finished_at"] = time.time()

        self._bench_task = asyncio.create_task(_runner())
        return {"ok": True, "job": self._bench_job_view()}

    async def do_benchmark_cancel(self, b):
        running = bool(
            (self._bench_task is not None and not self._bench_task.done())
            or (isinstance(self._bench_job, dict) and self._bench_job.get("running"))
        )
        self._bench_cancel = True
        if running and isinstance(self._bench_job, dict):
            self._bench_job["cancelling"] = True
        return {"ok": True, "cancelling": running, "job": self._bench_job_view()}

    # ---------- зрение рабочего стола (приватность) ----------
    async def get_desktop(self, q):
        iid = self.owner_instance()
        return self._desktop_status(iid)

    async def do_desktop_toggle(self, b):
        iid = self.owner_instance()
        try:
            on_val = (
                self._parse_opt_bool(b["on"])
                if "on" in b
                else (self._parse_opt_bool(b["enabled"]) if "enabled" in b else None)
            )
            win_only = self._parse_opt_bool(b["window_only"]) if "window_only" in b else None
        except ValueError:
            return self._json({"ok": False, "error": "некорректное булево значение"}, status=400)

        auto_sec = None
        if "auto_sec" in b and b["auto_sec"] is not None:
            raw_auto = b["auto_sec"]
            if isinstance(raw_auto, bool):
                return self._json({"ok": False, "error": "некорректный интервал auto_sec"}, status=400)
            try:
                auto_sec = max(0, min(600, int(float(raw_auto))))
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "некорректный интервал auto_sec"}, status=400)

        blocklist_val = None
        if "blocklist" in b and b["blocklist"] is not None:
            raw_bl = b["blocklist"]
            if isinstance(raw_bl, (list, tuple)):
                raw_bl = ", ".join(str(x or "").strip() for x in raw_bl if str(x or "").strip())
            elif not isinstance(raw_bl, str):
                return self._json({"ok": False, "error": "blocklist должен быть строкой"}, status=400)
            blocklist_val = raw_bl.strip()[:500]

        if on_val is not None:
            self._desktop().set_enabled(on_val)
        if win_only is not None:
            self.store.set_setting("desktop.window_only", "1" if win_only else "0")
        if auto_sec is not None:
            self.store.set_setting("desktop.auto_sec", str(auto_sec))
            self.store.set_setting("agi.desktop_auto_sec", str(auto_sec))
        if blocklist_val is not None:
            self.store.set_setting("desktop.blocklist", blocklist_val)

        return {"ok": True, "desktop": self._desktop_status(iid)}

    async def do_desktop_inspect(self, b):
        iid = self.owner_instance()
        if not iid:
            return {"ok": False, "blocked": False, "reason": "нет активного инстанса", "desktop": self._desktop_status(None)}
        question = " ".join(str(b.get("question") or "").split()).strip()[:300]
        try:
            win_only = self._parse_opt_bool(b["window_only"]) if "window_only" in b else None
        except ValueError:
            return self._json({"ok": False, "error": "некорректное значение window_only"}, status=400)
        res = await self._desktop().inspect(iid, question=question, window_only=win_only)
        out = dict(res) if isinstance(res, dict) else {"ok": False, "reason": "неизвестный ответ desktop.inspect"}
        if out.get("ts"):
            out["ts_str"] = self.ts(out.get("ts"))
        out["desktop"] = self._desktop_status(iid)
        return out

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
