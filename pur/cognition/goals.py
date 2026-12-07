"""GoalManager: автономное целеполагание Пур и мягкое смещение симуляции жизни.

Инварианты:
- не более 5 одновременно активных целей на инстанс (при добавлении 6-й автоматически
  ставится на паузу самая низкоприоритетная и давно не обновлявшаяся активная цель);
- активные цели без обновлений > 72 часов автоматически ставятся на паузу;
- новая активная цель создаётся с `shared=1, notified_progress=0.0` (не спамит инициативой);
  `shared=0` взводится ТОЛЬКО при завершении (`status='done'`) или сдвиге прогресса `>= 0.35`
  от `notified_progress`;
- `sync_sim_bias()` пишет ИСКЛЮЧИТЕЛЬНО в отдельный корневой ключ `instances.state["cognition_bias"]`
  (никогда не трогая `instances.state["life"]`!) с множителями `[0.5, 2.5]` и `until = now + 6*3600`;
- фоновые поисковые шаги любопытства (`kind="search"`) выполняются только в пределах
  `agi.max_search_day`, при наличии `mind.search`, не в офлайне и при связи `wifi`/`4g`.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .. import prompts
from ..repeats import norm as norm_text
from ..textutil import date_line, parse_json
from .contracts import COGNITION_BIAS_KEY, GOAL_BIAS_BOUNDS, get_mind_config, is_agi_enabled

log = logging.getLogger("cognition.goals")

MAX_ACTIVE_GOALS = 5
STALE_GOAL_SEC = 72 * 3600
PROGRESS_SHARE_DELTA = 0.35
BIAS_TTL_SEC = 6 * 3600
SEARCH_STATE_KEY = "cognition_search"
VALID_STATUSES = frozenset({"active", "paused", "done", "abandoned"})
VALID_DOMAINS = frozenset({"life", "social", "curiosity", "project", "mc", "chess", "tricky"})
FORBIDDEN_BIAS_ACTS = frozenset({"sleep", "clean", "clean_big", "traps", "chat", "chess"})

_FALLBACK_GOAL_REVIEW_SYS = (
    "[GOAL_REVIEW] Ты модуль целеполагания интерактивного персонажа. "
    "Отвечай строго одним валидным JSON-объектом без комментариев и текста вокруг."
)

_FALLBACK_GOAL_REVIEW = """Ты — внутреннее целеполагание {name}. Сейчас {now}.

ЖИЗНЬ СЕЙЧАС:
{life}

ТЕКУЩИЕ ЦЕЛИ:
{goals}

НЕДАВНИЕ СОБЫТИЯ:
{events}

ОТКРЫТЫЕ ПЕТЛИ (дела собеседника):
{loops}

УБЕЖДЕНИЯ И УРОКИ:
{beliefs}

ДНЕВНИК:
{diary}

ПРОЕКТЫ МИРА:
{projects}

ДОСТУПНЫЕ ЗАНЯТИЯ (для bias_act):
{activities}

Пересмотри цели (активных не больше 5). Верни только JSON:
{{
  "add": [{{"title": "короткая цель", "domain": "life|social|curiosity|project|mc|chess|tricky", "why": "зачем", "priority": 1-5, "bias_act": "id занятия или пусто", "bias_project": "id проекта или пусто", "steps": [{{"text": "шаг", "kind": "act|search", "query": "если kind=search"}}]}}],
  "update": [{{"id": 1, "status": "active|paused|done|abandoned", "progress": 0.0-1.0}}],
  "focus_project": "id проекта или пусто"
}}"""


def _parse_steps(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else []
        except ValueError:
            items = []
    else:
        items = []
    out: list[dict[str, Any]] = []
    for it in items:
        if isinstance(it, dict):
            out.append(dict(it))
        elif isinstance(it, str) and it.strip():
            out.append({"text": it.strip()[:160], "kind": "act", "done": False})
    return out[:12]


def _clamp_priority(val: Any) -> int:
    try:
        if isinstance(val, bool) or val is None:
            return 2
        return max(1, min(5, int(val)))
    except (TypeError, ValueError):
        return 2


def _clamp_progress(val: Any, default: float = 0.0) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        return max(0.0, min(1.0, float(val)))
    except (TypeError, ValueError):
        return default


def _clean_domain(val: Any) -> str:
    d = str(val or "life").strip().lower()
    return d if d in VALID_DOMAINS else "life"


def _row_to_dict(row: dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["steps"] = _parse_steps(d.get("steps"))
    return d


def _bias_unchanged(
    cur: Any,
    goal_bias: dict[str, dict[str, float]],
    goal_project: str,
    t: float,
) -> bool:
    if not isinstance(cur, dict):
        return False
    if str(cur.get("goal_project") or "") != goal_project:
        return False
    cur_bias = cur.get("goal_bias")
    if not isinstance(cur_bias, dict):
        cur_bias = {}
    if not cur_bias and not goal_bias:
        return True
    if set(cur_bias.keys()) != set(goal_bias.keys()):
        return False
    min_until = t + 1800.0
    for act, want in goal_bias.items():
        have = cur_bias.get(act)
        if not isinstance(have, dict):
            return False
        try:
            have_mult = float(have.get("mult"))
            have_until = float(have.get("until"))
        except (TypeError, ValueError):
            return False
        if abs(have_mult - float(want["mult"])) > 1e-6:
            return False
        if have_until <= min_until:
            return False
    return True


class GoalManager:
    def __init__(self, mind: Any, workspace: Any = None, beliefs: Any = None):
        self.mind = mind
        self.store = mind.store
        self.clock = mind.clock
        self.workspace = workspace
        self.beliefs = beliefs

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _enforce_active_cap(
        self,
        iid: int,
        max_allowed: int,
        t: float,
        exclude_id: int | None = None,
    ) -> int:
        rows = self.store.all(
            "SELECT id, priority, updated FROM goals WHERE instance_id=? AND status='active' "
            "ORDER BY priority ASC, updated ASC, id ASC",
            iid,
        )
        if exclude_id is not None:
            rows = [r for r in rows if r["id"] != exclude_id]
        excess = len(rows) - max_allowed
        if excess <= 0:
            return 0
        paused = 0
        for r in rows[:excess]:
            self.store.run(
                "UPDATE goals SET status='paused', shared=1, updated=? WHERE id=? AND instance_id=?",
                t, r["id"], iid,
            )
            if self.workspace is not None:
                self.workspace.remove(iid, "goal", f"goal:{r['id']}")
            paused += 1
        return paused

    def add(
        self,
        iid: int,
        title: str,
        domain: str = "life",
        why: str = "",
        priority: int = 2,
        bias_act: str = "",
        bias_project: str = "",
        parent_id: int | None = None,
        steps: list[dict[str, Any]] | None = None,
        due: float | None = None,
        now: float | None = None,
    ) -> int:
        clean_title = " ".join(str(title or "").split()).strip()[:160]
        if not clean_title:
            return 0
        t = self._now(now)
        dom = _clean_domain(domain)
        clean_why = " ".join(str(why or "").split()).strip()[:300]
        prio = _clamp_priority(priority)
        act = str(bias_act or "").strip()[:40]
        if act in FORBIDDEN_BIAS_ACTS:
            act = ""
        proj = str(bias_project or "").strip()[:60]
        steps_list = _parse_steps(steps)

        # Дедупликация среди активных целей по нормализованному заголовку.
        nt = norm_text(clean_title)
        if nt:
            for existing in self.store.all(
                "SELECT * FROM goals WHERE instance_id=? AND status='active'", iid
            ):
                if norm_text(existing["title"]) == nt:
                    new_prio = max(int(existing["priority"] or 2), prio)
                    new_why = clean_why or existing["why"]
                    new_act = act or existing["bias_act"]
                    new_proj = proj or existing["bias_project"]
                    new_steps = steps_list or _parse_steps(existing["steps"])
                    self.store.run(
                        "UPDATE goals SET priority=?, why=?, bias_act=?, bias_project=?, steps=?, updated=? "
                        "WHERE id=? AND instance_id=?",
                        new_prio, new_why, new_act, new_proj,
                        json.dumps(new_steps, ensure_ascii=False), t, existing["id"], iid,
                    )
                    self.sync_workspace(iid, t)
                    self.sync_sim_bias(iid, t)
                    return int(existing["id"])

        valid_parent = None
        if parent_id is not None:
            exists = self.store.val(
                "SELECT id FROM goals WHERE id=? AND instance_id=?", int(parent_id), iid
            )
            if exists:
                valid_parent = int(parent_id)

        # Жёсткий лимит <= 5 одновременно активных целей.
        self._enforce_active_cap(iid, MAX_ACTIVE_GOALS - 1, t)

        due_val = float(due) if due is not None else None
        gid = self.store.run(
            "INSERT INTO goals("
            "instance_id, parent_id, domain, title, why, priority, status, progress, "
            "bias_act, bias_project, steps, shared, notified_progress, due, created, updated, completed"
            ") VALUES(?,?,?,?,?,?,'active',0.0,?,?,?,1,0.0,?,?,?,NULL)",
            iid, valid_parent, dom, clean_title, clean_why, prio,
            act, proj, json.dumps(steps_list, ensure_ascii=False), due_val, t, t,
        )
        self.sync_workspace(iid, t)
        self.sync_sim_bias(iid, t)
        return int(gid)

    def set_status(
        self,
        iid: int,
        goal_id: int,
        status: str,
        progress: float | None = None,
        now: float | None = None,
    ) -> bool:
        row = self.store.one("SELECT * FROM goals WHERE id=? AND instance_id=?", goal_id, iid)
        if not row:
            return False
        st = str(status or row["status"]).strip().lower()
        if st not in VALID_STATUSES:
            return False
        t = self._now(now)
        old_status = row["status"]
        if progress is not None:
            new_prog = _clamp_progress(progress, float(row["progress"] or 0.0))
        elif st == "done":
            new_prog = 1.0
        else:
            new_prog = float(row["progress"] or 0.0)

        if st == "active" and old_status != "active":
            self._enforce_active_cap(iid, MAX_ACTIVE_GOALS - 1, t, exclude_id=goal_id)

        notified = float(row["notified_progress"] or 0.0)
        shared = int(row["shared"] if row["shared"] is not None else 1)
        if st == "done" and old_status != "done":
            shared = 0
        elif st == "active" and (new_prog - notified) >= PROGRESS_SHARE_DELTA - 1e-9:
            shared = 0
        elif st in ("paused", "abandoned"):
            shared = 1

        if st == "done":
            completed = row["completed"] if (old_status == "done" and row["completed"]) else t
        elif st == "active":
            completed = None
        else:
            completed = row["completed"]

        self.store.run(
            "UPDATE goals SET status=?, progress=?, shared=?, completed=?, updated=? "
            "WHERE id=? AND instance_id=?",
            st, new_prog, shared, completed, t, goal_id, iid,
        )
        self.sync_workspace(iid, t)
        self.sync_sim_bias(iid, t)
        return True

    def delete(self, iid: int, goal_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM goals WHERE id=? AND instance_id=?",
            (goal_id, iid),
        )
        if cur.rowcount <= 0:
            return False
        if self.workspace is not None:
            self.workspace.remove(iid, "goal", f"goal:{goal_id}")
        self.sync_sim_bias(iid)
        return True

    def active(self, iid: int, limit: int = MAX_ACTIVE_GOALS) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM goals WHERE instance_id=? AND status='active' "
            "ORDER BY priority DESC, updated DESC, id DESC LIMIT ?",
            iid, lim,
        )
        return [_row_to_dict(r) for r in rows]

    def list_all(self, iid: int, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM goals WHERE instance_id=? "
            "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 WHEN 'done' THEN 2 ELSE 3 END, "
            "priority DESC, updated DESC, id DESC LIMIT ?",
            iid, lim,
        )
        return [_row_to_dict(r) for r in rows]

    def auto_pause_stale(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        cutoff = t - STALE_GOAL_SEC
        stale = self.store.all(
            "SELECT id FROM goals WHERE instance_id=? AND status='active' AND updated<?",
            iid, cutoff,
        )
        paused = 0
        if stale:
            self.store.run(
                "UPDATE goals SET status='paused', shared=1, updated=? "
                "WHERE instance_id=? AND status='active' AND updated<?",
                t, iid, cutoff,
            )
            if self.workspace is not None:
                for r in stale:
                    self.workspace.remove(iid, "goal", f"goal:{r['id']}")
            paused += len(stale)
        paused += self._enforce_active_cap(iid, MAX_ACTIVE_GOALS, t)
        if paused:
            self.sync_workspace(iid, t)
            self.sync_sim_bias(iid, t)
        return paused

    def sync_workspace(self, iid: int, now: float | None = None) -> None:
        if self.workspace is None:
            return
        t = self._now(now)
        actives = self.active(iid, limit=MAX_ACTIVE_GOALS)
        keep_keys: set[str] = set()
        for g in actives[:2]:
            key = f"goal:{g['id']}"
            keep_keys.add(key)
            pct = int(round(float(g.get("progress") or 0.0) * 100))
            txt = f"{g['title']} ({pct}%)" if pct > 0 else g["title"]
            sal = min(0.85, 0.45 + 0.08 * int(g.get("priority") or 2))
            self.workspace.put(iid, "goal", key, txt, salience=sal, ttl_sec=12 * 3600, now=t)
        # Убираем из рабочей памяти цели, которые больше не в топе активных.
        ws_goals = self.store.all(
            "SELECT key FROM workspace_items WHERE instance_id=? AND slot='goal'", iid
        )
        for row in ws_goals:
            if row["key"] not in keep_keys:
                self.workspace.remove(iid, "goal", row["key"])

    def sync_sim_bias(self, iid: int, now: float | None = None) -> dict[str, Any]:
        """Записать advisory-смещение целей ТОЛЬКО в `instances.state[COGNITION_BIAS_KEY]`."""
        t = self._now(now)
        lo, hi = GOAL_BIAS_BOUNDS
        until = t + BIAS_TTL_SEC
        actives = self.active(iid, limit=MAX_ACTIVE_GOALS)

        goal_bias: dict[str, dict[str, float]] = {}
        goal_project = ""
        for g in actives:
            act = str(g.get("bias_act") or "").strip()
            if act and act not in FORBIDDEN_BIAS_ACTS:
                prio = _clamp_priority(g.get("priority"))
                base_mult = 1.0 + 0.25 * prio  # 1.25 .. 2.25
                if act in goal_bias:
                    combined = goal_bias[act]["mult"] + 0.15
                else:
                    combined = base_mult
                clamped = round(max(lo, min(hi, float(combined))), 2)
                goal_bias[act] = {"mult": clamped, "until": until}
            proj = str(g.get("bias_project") or "").strip()
            if proj and not goal_project:
                goal_project = proj

        payload: dict[str, Any] = {
            "goal_bias": goal_bias,
            "goal_project": goal_project,
        }
        try:
            row = self.store.one(
                f"SELECT id, CASE WHEN state IS NOT NULL AND json_valid(state) "
                f"THEN json_extract(state, '$.{COGNITION_BIAS_KEY}') END AS cb "
                f"FROM instances WHERE id=?",
                iid,
            )
        except Exception:
            row = self.store.one("SELECT id FROM instances WHERE id=?", iid)
            if row is not None:
                row["cb"] = (self.store.get_state("instances", iid) or {}).get(COGNITION_BIAS_KEY)
        if row is None:
            return payload

        raw_cb = row.get("cb")
        if isinstance(raw_cb, str):
            try:
                cur = json.loads(raw_cb)
            except ValueError:
                cur = {}
        elif isinstance(raw_cb, dict):
            cur = raw_cb
        else:
            cur = {}

        if _bias_unchanged(cur, goal_bias, goal_project, t):
            return payload

        # Никогда не трогаем ключ `life` — патчим строго отдельный корневой ключ `cognition_bias`.
        self.store.patch_state("instances", iid, **{COGNITION_BIAS_KEY: payload})
        return payload

    def search_count_today(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        day = self.clock.local(t).strftime("%Y-%m-%d")
        st = self.store.get_state("instances", iid) or {}
        rec = st.get(SEARCH_STATE_KEY) or {}
        if isinstance(rec, dict) and rec.get("day") == day:
            return int(rec.get("count") or 0)
        return 0

    def _bump_search_count(self, iid: int, t: float) -> int:
        day = self.clock.local(t).strftime("%Y-%m-%d")
        cur = self.search_count_today(iid, t) + 1
        self.store.patch_state("instances", iid, **{SEARCH_STATE_KEY: {"day": day, "count": cur}})
        return cur

    def _can_curiosity_search(self, iid: int, t: float) -> bool:
        if getattr(self.mind, "search", None) is None:
            return False
        sim = getattr(self.mind, "sim", None)
        if sim is not None:
            if getattr(getattr(sim, "weather", None), "offline", False):
                return False
            st = sim.get(iid)
            place = sim.place_at(st, t)
            sig = sim.signal(place)
            if sig not in ("wifi", "4g"):
                return False
        return True

    async def _run_curiosity_searches(self, iid: int, t: float) -> int:
        cfg = get_mind_config(self.store)
        max_day = cfg["agi.max_search_day"]
        if max_day <= 0 or not self._can_curiosity_search(iid, t):
            return 0
        used = self.search_count_today(iid, t)
        remaining = max_day - used
        if remaining <= 0:
            return 0

        ran = 0
        for g in self.active(iid, limit=MAX_ACTIVE_GOALS):
            if remaining <= 0:
                break
            steps = list(g.get("steps") or [])
            changed = False
            for step in steps:
                if remaining <= 0:
                    break
                if not isinstance(step, dict):
                    continue
                if str(step.get("kind") or "").lower() != "search" or step.get("done"):
                    continue
                query = str(step.get("query") or step.get("text") or g["title"]).strip()[:120]
                if not query:
                    continue
                try:
                    result = await self.mind.search.find(query)
                except Exception as e:
                    log.warning("поиск любопытства «%s» не удался: %s", query, str(e)[:120])
                    result = ""
                self._bump_search_count(iid, t)
                remaining -= 1
                ran += 1
                step["done"] = True
                if result:
                    snippet = " ".join(str(result).split())[:220]
                    step["result"] = snippet
                    if self.workspace is not None:
                        self.workspace.put(
                            iid, "curiosity", f"search:{g['id']}",
                            f"нашла про «{query}»: {snippet[:150]}",
                            salience=0.68, ttl_sec=12 * 3600, now=t,
                        )
                changed = True
            if changed:
                self.store.run(
                    "UPDATE goals SET steps=?, updated=? WHERE id=? AND instance_id=?",
                    json.dumps(steps, ensure_ascii=False), t, g["id"], iid,
                )
                done_n = sum(1 for s in steps if isinstance(s, dict) and s.get("done"))
                ratio = done_n / max(1, len(steps))
                new_prog = max(float(g.get("progress") or 0.0), min(1.0, ratio))
                new_status = "done" if done_n >= len(steps) and len(steps) > 0 else "active"
                self.set_status(iid, g["id"], new_status, progress=new_prog, now=t)
        return ran

    def _valid_activities_and_projects(self, iid: int) -> tuple[set[str], set[str], str, str]:
        sim = getattr(self.mind, "sim", None)
        valid_acts: set[str] = set()
        valid_projs: set[str] = set()
        act_lines: list[str] = []
        proj_lines: list[str] = []
        if sim is not None:
            for aid, a in (sim.acts or {}).items():
                if a.get("trigger") in ("external", "duty") or aid in FORBIDDEN_BIAS_ACTS:
                    continue
                valid_acts.add(aid)
                act_lines.append(f"- {aid}: {a.get('name', aid)}")
            snap = sim.snapshot(iid)
            for p in snap.get("projects") or []:
                valid_projs.add(p["id"])
                proj_lines.append(f"- {p['id']}: {p.get('name', p['id'])} ({p.get('state', '')})")
        return (
            valid_acts,
            valid_projs,
            "\n".join(proj_lines) or "(нет активных проектов)",
            "\n".join(act_lines) or "(нет списка)",
        )

    async def review(self, iid: int, now: float | None = None) -> dict[str, Any] | None:
        if not is_agi_enabled(self.store, "agi.goals"):
            return None
        t = self._now(now)
        self.auto_pause_stale(iid, t)

        sim = getattr(self.mind, "sim", None)
        char = getattr(self.mind, "char", None)
        name = char.name if char is not None else "Пур"
        life_txt = "\n".join(sim.describe(iid)) if sim is not None else "(нет данных)"

        all_goals = self.list_all(iid, limit=15)
        goals_txt = "\n".join(
            f"#{g['id']} [{g['status']}, p={g['priority']}, {int(round(float(g['progress']) * 100))}%] "
            f"{g['title']}"
            + (f" — {g['why']}" if g.get("why") else "")
            + (f" (act={g['bias_act']})" if g.get("bias_act") else "")
            + (f" (proj={g['bias_project']})" if g.get("bias_project") else "")
            for g in all_goals
        ) or "(пока нет)"

        ev_rows = self.store.all(
            "SELECT ts, text FROM events WHERE instance_id=? AND ts>? ORDER BY ts DESC LIMIT 12",
            iid, t - 48 * 3600,
        )
        events_txt = "\n".join(
            f"- [{self.clock.local(e['ts']):%d.%m %H:%M}] {e['text']}" for e in reversed(ev_rows)
        ) or "(нет)"

        loop_rows = self.store.all(
            "SELECT text, ask, due FROM loops WHERE instance_id=? AND status IN ('open','asked') "
            "ORDER BY due LIMIT 8",
            iid,
        )
        loops_txt = "\n".join(
            f"- {x['text']} ({x['ask']})" for x in loop_rows
        ) or "(нет)"

        bel_rows = self.beliefs.top_for(iid, limit=6) if self.beliefs is not None else []
        beliefs_txt = "\n".join(
            f"- [{b['domain']}] {b['rule']} ({b['confidence']:.2f})" for b in bel_rows
        ) or "(нет)"

        diary_rows = self.store.all(
            "SELECT day, kind, text FROM diary WHERE instance_id=? AND kind IN ('day','episode') "
            "ORDER BY id DESC LIMIT 3",
            iid,
        )
        diary_txt = "\n".join(
            f"- [{d['day']}] {d['text']}" for d in reversed(diary_rows)
        ) or "(нет)"

        valid_acts, valid_projs, projects_txt, activities_txt = self._valid_activities_and_projects(iid)

        sys_prompt = getattr(prompts, "GOAL_REVIEW_SYS", _FALLBACK_GOAL_REVIEW_SYS)
        user_tpl = getattr(prompts, "GOAL_REVIEW", _FALLBACK_GOAL_REVIEW)
        user_prompt = user_tpl.format(
            name=name,
            now=date_line(self.clock.local(t)),
            life=life_txt,
            goals=goals_txt,
            events=events_txt,
            loops=loops_txt,
            beliefs=beliefs_txt,
            diary=diary_txt,
            projects=projects_txt,
            activities=activities_txt,
        )

        data: dict[str, Any] = {}
        llm = getattr(self.mind, "llm", None)
        if llm is not None:
            try:
                raw = await llm.chat(
                    "smart",
                    [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
                    max_tokens=900,
                    temperature=0.4,
                    json_mode=True,
                )
                parsed = parse_json(raw)
                if isinstance(parsed, dict):
                    data = parsed
            except Exception as e:
                log.warning("пересмотр целей #%s не удался: %s", iid, str(e)[:160])

        updated = 0
        raw_updates = data.get("update")
        if not isinstance(raw_updates, list):
            raw_updates = []
        for item in raw_updates[:10]:
            if not isinstance(item, dict):
                continue
            try:
                gid = int(str(item.get("id", "")).lstrip("#"))
            except (TypeError, ValueError):
                continue
            row = self.store.one("SELECT * FROM goals WHERE id=? AND instance_id=?", gid, iid)
            if not row:
                continue
            st = str(item.get("status") or row["status"]).strip().lower()
            prog = item.get("progress")
            prog_val = _clamp_progress(prog, float(row["progress"] or 0.0)) if prog is not None else None
            if self.set_status(iid, gid, st, progress=prog_val, now=t):
                updated += 1

        added = 0
        raw_adds = data.get("add")
        if not isinstance(raw_adds, list):
            raw_adds = []
        for item in raw_adds[:2]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            act = str(item.get("bias_act") or "").strip()
            if valid_acts and act and act not in valid_acts:
                act = ""
            proj = str(item.get("bias_project") or "").strip()
            if valid_projs and proj and proj not in valid_projs:
                proj = ""
            gid = self.add(
                iid,
                title=title,
                domain=str(item.get("domain") or "life"),
                why=str(item.get("why") or ""),
                priority=_clamp_priority(item.get("priority", 2)),
                bias_act=act,
                bias_project=proj,
                steps=item.get("steps") if isinstance(item.get("steps"), list) else None,
                now=t,
            )
            if gid:
                added += 1

        focus_project = str(data.get("focus_project") or "").strip()
        if focus_project and (not valid_projs or focus_project in valid_projs):
            # Если фокусный проект указан явно, отразим его в bias, если активные цели его не задали.
            bias = self.sync_sim_bias(iid, t)
            if not bias.get("goal_project") and self.store.val("SELECT id FROM instances WHERE id=?", iid):
                bias["goal_project"] = focus_project
                self.store.patch_state("instances", iid, **{COGNITION_BIAS_KEY: bias})
        else:
            self.sync_sim_bias(iid, t)

        searches = await self._run_curiosity_searches(iid, t)
        self.sync_workspace(iid, t)
        return {"added": added, "updated": updated, "searches": searches}
