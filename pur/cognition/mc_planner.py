"""Многошаговый замкнутый планировщик для Minecraft (Observe -> Plan -> Act -> Verify -> Replan).

Работает поверх WS v2 (`MinecraftPlatform.send_skill` / `cancel_skill`) и `skill_rpc.js`.
Гарантии безопасности:
- Никогда не удерживает `mind.lock(cid)`;
- Отказывается стартовать внутри реакции на событие (`_handling_event`), при выключенном `agi.mc_autonomy` или вне мира;
- Ограничен по числу шагов (`agi.mc_max_steps`, по умолчанию 6) и общему времени (120 с по `clock.time()`);
- При `status == "cancelled"`, `owner_stop`, `death` или разрыве WS немедленно прерывает весь план без перепланирования;
- При `failed`/`timeout` фиксирует `prediction_error` (`domain="mc"`) и перепланирует следующий шаг;
- Сохраняет усвоенные уроки в `BeliefStore(domain="mc")`, сводку в `GlobalWorkspace` и веху в `events(source='minecraft')`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from .. import prompts
from ..textutil import parse_json
from .contracts import get_mind_config, is_agi_enabled

log = logging.getLogger("mc_planner")

AVAILABLE_SKILLS: dict[str, str] = {
    "goto_pos": "пойти на координаты {x, y, z, radius?, hurry?}",
    "approach_entity": "подойти к игроку/мобу {target|name|entity_id, radius?}",
    "follow": "следовать за игроком {target?, distance?}",
    "stop": "остановиться и отменить текущее действие {}",
    "scan_area": "осмотреть окрестности (блоки, станции, мобы, места) {radius?}",
    "inspect_container": "открыть и осмотреть ближайший сундук/бочку {x?, y?, z?}",
    "inspect_furnace": "осмотреть ближайшую печку/коптильню/плавильню {x?, y?, z?}",
    "eat_food": "поесть лучшую еду из инвентаря {}",
    "flee_threat": "отступить от ближайшей угрозы {distance?}",
    "gather_block": "добыть ресурс/блок {block|item, count?}",
    "craft_item": "скрафтить предмет (с авто-цепочкой) {item, count?}",
    "smelt_item": "переплавить предмет в печке {item, count?}",
    "build_structure": "построить структуру {structure: shelter|bridge|stairs|wall|torch|crafting_table|furnace|chest|bed, count?}",
    "sleep_bed": "лечь спать в ближайшую свободную кровать {}",
}

_FALLBACK_MC_PLAN_SYS = (
    "[MC_PLAN] Ты планировщик воплощённых действий Пур в Minecraft. "
    "На каждом шаге выбирай ровно один доступный RPC-навык, либо завершай/отменяй цель. "
    "Отвечай строго одним валидным JSON-объектом без текста вокруг."
)

_FALLBACK_MC_PLAN = """Цель в Minecraft: {goal}
Шаг: {step}/{max_steps}

Текущее состояние тела:
{state}

Последние события:
{events}

История шагов этого плана:
{history}

Усвоенные уроки Minecraft:
{beliefs}

Доступные навыки:
{skills}

Верни строго один JSON-объект:
{{"done": false, "abort": false, "summary": "краткий статус/итог", "skill": "имя_навыка", "params": {{}}, "expected": "что ожидаешь получить от шага", "lesson": "короткий урок, если есть, иначе пустая строка"}}
Правила:
- Если цель уже выполнена — верни "done": true и краткий "summary" (и опционально "lesson").
- Если цель сейчас невыполнима или опасна — верни "abort": true и причину в "summary".
- Иначе выбери ровно один навык из списка выше и заполни "params" и "expected"."""


def _format_skills() -> str:
    return "\n".join(f"- {name}: {desc}" for name, desc in AVAILABLE_SKILLS.items())


def _format_events(events: list[dict[str, Any]]) -> str:
    if not events:
        return "(нет)"
    lines = []
    for ev in events[-6:]:
        kind = ev.get("kind", "")
        summary = ev.get("summary", "")
        lines.append(f"- [{kind}] {summary}" if kind else f"- {summary}")
    return "\n".join(lines)


def _format_history(history: list[dict[str, Any]]) -> str:
    if not history:
        return "(пока шагов не было)"
    lines = []
    for item in history[-8:]:
        params_s = json.dumps(item.get("params") or {}, ensure_ascii=False)
        lines.append(
            f"{item['step']}. {item['skill']}({params_s}) -> {item['status']}: {item.get('summary', '')}"
        )
    return "\n".join(lines)


def _format_beliefs(beliefs: list[dict[str, Any]]) -> str:
    if not beliefs:
        return "(нет)"
    return "\n".join(f"- {b.get('rule', '')}" for b in beliefs[:6] if b.get("rule"))


class McGoalExecutor:
    """Асинхронный цикл Observe -> Plan -> Act -> Verify -> Replan для Minecraft WS v2."""

    def __init__(
        self,
        mind: Any = None,
        store: Any = None,
        llm: Any = None,
        clock: Any = None,
        workspace: Any = None,
        beliefs: Any = None,
        metacog: Any = None,
        skills: Any = None,
        counterfactual: Any = None,
        mc: Any = None,
        wall_timeout: float = 120.0,
        skill_timeout: float = 25.0,
    ):
        self.mind = mind
        self.store = store if store is not None else getattr(mind, "store", None)
        self.llm = llm if llm is not None else getattr(mind, "llm", None)
        self.clock = clock if clock is not None else getattr(mind, "clock", None)
        self._workspace = workspace
        self._beliefs = beliefs
        self._metacog = metacog
        self._skills = skills
        self._counterfactual = counterfactual
        self._mc = mc
        self.wall_timeout = max(1.0, float(wall_timeout))
        self.skill_timeout = max(0.2, float(skill_timeout))
        self._active: dict[str, Any] | None = None
        self._abort_reason: str | None = None
        self._abort_event: asyncio.Event | None = None
        self._running = False

    def _now(self) -> float:
        if self.clock is not None and hasattr(self.clock, "time"):
            return float(self.clock.time())
        if self.mind is not None and hasattr(self.mind, "now"):
            return float(self.mind.now())
        return time.time()

    def _get_mc(self) -> Any:
        if self._mc is not None:
            return self._mc
        platforms = getattr(self.mind, "platforms", None)
        if isinstance(platforms, dict):
            return platforms.get("minecraft")
        return None

    def _get_workspace(self) -> Any:
        if self._workspace is not None:
            return self._workspace
        cog = getattr(self.mind, "cognition", None)
        return getattr(cog, "workspace", None)

    def _get_beliefs(self) -> Any:
        if self._beliefs is not None:
            return self._beliefs
        cog = getattr(self.mind, "cognition", None)
        return getattr(cog, "beliefs", None)

    def _get_metacog(self) -> Any:
        if self._metacog is not None:
            return self._metacog
        cog = getattr(self.mind, "cognition", None)
        return getattr(cog, "metacog", None)

    def _get_skills(self) -> Any:
        if self._skills is not None:
            return self._skills
        cog = getattr(self.mind, "cognition", None)
        return getattr(cog, "skills", None)

    def _get_counterfactual(self) -> Any:
        if self._counterfactual is not None:
            return self._counterfactual
        cog = getattr(self.mind, "cognition", None)
        return getattr(cog, "counterfactual", None)

    def _check_step_risk(
        self,
        iid: int,
        mc: Any,
        goal: str,
        skill: str,
        params: dict[str, Any],
        expected: str,
    ) -> str:
        """Быстрая детерминированная (zero-LLM) проверка риска шага через CounterfactualSimulator."""
        cf = self._get_counterfactual()
        if (
            cf is None
            or not iid
            or not is_agi_enabled(self.store, "agi.counterfactual")
            or not callable(getattr(cf, "should_simulate", None))
            or not callable(getattr(cf, "simulate_options", None))
        ):
            return ""
        safe_skills = ("flee_threat", "eat_food", "stop", "sleep_bed")
        raw_st = getattr(mc, "state", None)
        mc_state_eval: dict[str, Any] = dict(raw_st) if isinstance(raw_st, dict) else {}
        has_threat = bool(mc_state_eval.get("threats") or mc_state_eval.get("threat") or mc_state_eval.get("hostiles"))
        if not has_threat and mc_state_eval.get("threat_dist") is not None:
            try:
                has_threat = float(mc_state_eval["threat_dist"]) <= 12.0
            except (TypeError, ValueError):
                has_threat = False
        if has_threat:
            mc_state_eval["threat"] = True
        low_hp = False
        hp_val = mc_state_eval.get("hp", mc_state_eval.get("health"))
        if hp_val is not None and not isinstance(hp_val, bool):
            try:
                low_hp = float(hp_val) <= 10.0
            except (TypeError, ValueError):
                low_hp = False

        has_risky_intent = (skill not in safe_skills) and (has_threat or low_hp)
        params_s = json.dumps(params, ensure_ascii=False)
        situation = f"цель: {goal}; состояние: {self._describe_world(mc)}; шаг: {skill}({params_s})"
        try:
            if not cf.should_simulate(
                iid,
                situation,
                domain="mc",
                has_risky_intent=has_risky_intent,
                mc_state=mc_state_eval,
            ):
                return ""
            planned_desc = f"продолжить напролом {skill}({params_s}): {expected or goal}" if (has_threat or low_hp) and skill not in safe_skills else f"выполнить {skill}({params_s}): {expected or goal}"
            opts = (
                [planned_desc]
                if skill in safe_skills
                else [planned_desc, "отойти от угрозы и поесть в безопасном месте (flee_threat / eat_food)"]
            )
            sim_res = cf.simulate_options(
                iid,
                situation,
                options=opts,
                domain="mc",
                beliefs=self._get_beliefs(),
                metacog=self._get_metacog(),
            )
        except Exception:
            log.exception("mc_planner: ошибка детерминированной проверки риска")
            return ""
        if not isinstance(sim_res, dict):
            return ""
        overall_risk = float(sim_res.get("risk") or 0.0)
        scores_list = sim_res.get("scores") or []
        planned_risk = (
            float(scores_list[0].get("risk") or 0.0)
            if scores_list and isinstance(scores_list[0], dict)
            else overall_risk
        )
        step_risk = max(overall_risk, planned_risk)
        avoid_list = sim_res.get("avoid") or []
        if step_risk >= 0.75 and avoid_list:
            rendered = ""
            if callable(getattr(cf, "render_prompt", None)):
                try:
                    rendered = cf.render_prompt(sim_res, max_chars=240)
                except Exception:
                    rendered = ""
            caution = rendered or (
                f"ОСТОРОЖНО (риск {int(round(step_risk * 100))}%): "
                f"{sim_res.get('hint') or 'оцени безопасность'}; "
                f"избегай: {', '.join(str(x) for x in avoid_list[:2])}"
            )
            log.info("mc_planner: высокий риск шага %s (%.2f): %s", skill, step_risk, caution[:160])
            return caution
        return ""

    def _record_skill_experience(
        self,
        iid: int,
        goal: str,
        history: list[dict[str, Any]],
        completed: bool,
        matched_skill_ids: list[int],
    ) -> int | None:
        if not iid or not history:
            return None
        executed = [h for h in history if str(h.get("skill") or "").lower() in AVAILABLE_SKILLS]
        if not executed:
            return None
        skills_lib = self._get_skills()
        if skills_lib is None or not is_agi_enabled(self.store, "agi.skills"):
            return None
        now = self._now()
        distilled_id: int | None = None
        try:
            if hasattr(skills_lib, "distill_from_trace"):
                distilled_id = skills_lib.distill_from_trace(
                    iid, "mc", goal, history, ok=bool(completed), now=now
                )
        except Exception:
            log.exception("mc_planner: ошибка дистилляции навыка из трассы")
        if hasattr(skills_lib, "record_outcome"):
            seen: set[int] = set()
            for sid in matched_skill_ids:
                if sid is None or sid == distilled_id or sid in seen:
                    continue
                seen.add(sid)
                try:
                    skills_lib.record_outcome(iid, sid, ok=bool(completed), now=now)
                except Exception:
                    log.exception("mc_planner: ошибка обновления мастерства навыка #%s", sid)
        return distilled_id

    def active_state(self) -> dict[str, Any] | None:
        return dict(self._active) if self._active is not None else None

    def abort(self, reason: str = "owner_stop") -> bool:
        was_running = self._running or self._active is not None
        self._abort_reason = str(reason or "owner_stop")
        if self._active is not None:
            self._active["abort_reason"] = self._abort_reason
        if self._abort_event is not None:
            self._abort_event.set()
        return was_running

    def _put_workspace(self, iid: int, content: str, salience: float = 0.65):
        ws = self._get_workspace()
        if ws is None or not iid or not content:
            return
        try:
            ws.put(iid, "mc_plan", "last", content[:260], salience, ttl_sec=1800, now=self._now())
        except Exception:
            log.exception("mc_planner: ошибка записи в GlobalWorkspace")

    def _save_lesson(self, iid: int, lesson: str, confidence: float = 0.6):
        clean = str(lesson or "").strip()
        if not clean or not iid:
            return
        beliefs = self._get_beliefs()
        if beliefs is None:
            return
        try:
            beliefs.add_or_reinforce(iid, "mc", clean[:280], confidence=confidence, now=self._now())
        except Exception:
            log.exception("mc_planner: ошибка сохранения убеждения")

    def _record_error(
        self,
        iid: int,
        expected: str,
        actual: str,
        surprise: float = 0.65,
        lesson: str | None = None,
    ):
        if not iid:
            return
        now = self._now()
        clean_lesson = str(lesson or "").strip() or None
        metacog = self._get_metacog()
        if metacog is not None and hasattr(metacog, "record_error"):
            try:
                metacog.record_error(
                    iid,
                    "mc",
                    str(expected)[:240],
                    str(actual)[:240],
                    surprise=float(surprise),
                    lesson_text=clean_lesson,
                    now=now,
                )
                return
            except Exception:
                log.exception("mc_planner: ошибка записи prediction_error")
        if clean_lesson:
            self._save_lesson(iid, clean_lesson, confidence=0.6)

    def _log_milestone(self, mc: Any, iid: int, text: str, significance: int = 1):
        clean = str(text or "").strip()
        if not clean:
            return
        if mc is not None and hasattr(mc, "log_milestone"):
            if mc.log_milestone(clean, significance=significance):
                return
        if self.store is not None and iid:
            try:
                self.store.run(
                    "INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,1)",
                    iid, self._now(), "minecraft", clean[:300], max(1, min(3, int(significance))), "minecraft",
                )
            except Exception:
                log.exception("mc_planner: не удалось записать веху в events")

    def _describe_world(self, mc: Any) -> str:
        desc = mc.describe_status() if hasattr(mc, "describe_status") else ""
        st = getattr(mc, "state", None)
        extras = []
        if isinstance(st, dict):
            if st.get("oxygen") is not None:
                extras.append(f"кислород {st['oxygen']}/20")
            if st.get("threat_dist") is not None:
                extras.append(f"ближайшая угроза {st['threat_dist']}м")
        if extras:
            desc = (desc + "; " if desc else "") + "; ".join(extras)
        return desc or "в мире Minecraft"

    async def _await_or_abort(self, coro) -> tuple[bool, Any]:
        """Дождаться корутины или немедленно прерваться при self._abort_event."""
        task = asyncio.create_task(coro)
        abort_task = asyncio.create_task(self._abort_event.wait())
        try:
            done, pending = await asyncio.wait(
                {task, abort_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
                try:
                    await p
                except (asyncio.CancelledError, Exception):
                    pass
            if self._abort_reason is not None or abort_task in done:
                return True, None
            return False, task.result()
        except asyncio.CancelledError:
            for t in (task, abort_task):
                if not t.done():
                    t.cancel()
            raise

    async def run_goal(self, cid: int, iid: int, goal_text: str) -> dict[str, Any]:
        goal = str(goal_text or "").strip()
        if not goal:
            return {"ok": False, "status": "refused", "reason": "empty_goal", "steps": 0, "summary": "", "history": []}

        mc = self._get_mc()
        if mc is None:
            return {"ok": False, "status": "refused", "reason": "no_minecraft", "steps": 0, "summary": "Minecraft-мост недоступен", "history": []}
        if getattr(mc, "_handling_event", False):
            return {"ok": False, "status": "refused", "reason": "handling_event", "steps": 0, "summary": "запрещён старт плана внутри события", "history": []}
        if not is_agi_enabled(self.store, "agi.mc_autonomy"):
            return {"ok": False, "status": "refused", "reason": "autonomy_disabled", "steps": 0, "summary": "автономность Minecraft выключена", "history": []}
        if not getattr(mc, "in_world", False) or (hasattr(mc, "can_deliver") and not mc.can_deliver()):
            return {"ok": False, "status": "refused", "reason": "not_in_world", "steps": 0, "summary": "бот не в мире Minecraft", "history": []}
        if self.llm is None:
            return {"ok": False, "status": "refused", "reason": "no_llm", "steps": 0, "summary": "LLM недоступен", "history": []}
        if self._running:
            return {"ok": False, "status": "busy", "reason": "already_running", "steps": 0, "summary": "уже выполняется другой план", "history": []}

        max_steps = get_mind_config(self.store)["agi.mc_max_steps"]
        started_ts = self._now()
        self._running = True
        self._abort_reason = None
        self._abort_event = asyncio.Event()
        self._active = {
            "cid": cid,
            "iid": iid,
            "goal": goal,
            "step": 0,
            "max_steps": max_steps,
            "skill": None,
            "started_ts": started_ts,
            "abort_reason": None,
        }

        history: list[dict[str, Any]] = []
        steps_run = 0
        parse_failures = 0
        outcome_ok: bool | None = None
        matched_skill_ids: list[int] = []
        caution_hint: str = ""

        skills_lib = self._get_skills()
        if skills_lib is not None and iid and is_agi_enabled(self.store, "agi.skills"):
            try:
                if hasattr(skills_lib, "match"):
                    matched_skill_ids = [
                        int(sk["id"])
                        for sk in skills_lib.match(iid, goal, domain="mc", limit=2)
                        if sk.get("id") is not None
                    ]
            except Exception:
                log.exception("mc_planner: ошибка подбора навыков из SkillLibrary")

        try:
            sys_prompt = getattr(prompts, "MC_PLAN_SYS", _FALLBACK_MC_PLAN_SYS)
            plan_tpl = getattr(prompts, "MC_PLAN", _FALLBACK_MC_PLAN)
            skills_text = _format_skills()

            for step in range(1, max_steps + 1):
                if self._abort_reason:
                    outcome_ok = False
                    return self._finish_abort(iid, goal, self._abort_reason, steps_run, history)
                if not getattr(mc, "in_world", False) or (hasattr(mc, "can_deliver") and not mc.can_deliver()):
                    outcome_ok = False
                    return self._finish_abort(iid, goal, "disconnect", steps_run, history)
                if self._now() - started_ts >= self.wall_timeout:
                    outcome_ok = False
                    summary = f"план «{goal}» прерван по общему лимиту времени"
                    self._record_error(iid, f"выполнить «{goal}» за {int(self.wall_timeout)}с", "истекло общее время плана", surprise=0.6)
                    self._put_workspace(iid, summary, salience=0.6)
                    return {"ok": False, "status": "timeout", "reason": "deadline", "goal": goal, "steps": steps_run, "summary": summary, "history": history}

                self._active["step"] = step
                self._active["skill"] = None

                beliefs_obj = self._get_beliefs()
                beliefs_list = beliefs_obj.top_for(iid, domains=("mc",), limit=6) if beliefs_obj is not None and iid else []
                beliefs_block = _format_beliefs(beliefs_list)

                skills_lib = self._get_skills()
                if skills_lib is not None and iid and is_agi_enabled(self.store, "agi.skills"):
                    try:
                        playbooks = skills_lib.render_for_planner(iid, goal, domain="mc", limit=2)
                        if playbooks:
                            beliefs_block = f"{beliefs_block}\n\n{playbooks}" if beliefs_block != "(нет)" else playbooks
                    except Exception:
                        log.exception("mc_planner: ошибка рендера SkillLibrary")

                state_txt = self._describe_world(mc)
                if caution_hint:
                    state_txt = f"{state_txt}\n{caution_hint}"
                    caution_hint = ""

                user_prompt = plan_tpl.format(
                    goal=goal,
                    state=state_txt,
                    events=_format_events(getattr(mc, "last_events", []) or []),
                    history=_format_history(history),
                    beliefs=beliefs_block,
                    skills=skills_text,
                    step=step,
                    max_steps=max_steps,
                )

                try:
                    aborted, raw = await self._await_or_abort(
                        self.llm.chat(
                            "smart",
                            [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            max_tokens=450,
                            temperature=0.2,
                            json_mode=True,
                        )
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    outcome_ok = False
                    log.warning("mc_planner: ошибка LLM на шаге %d: %s", step, e)
                    summary = f"ошибка планировщика: {e}"
                    self._put_workspace(iid, f"Minecraft: {summary}", salience=0.55)
                    return {"ok": False, "status": "failed", "reason": "llm_error", "goal": goal, "steps": steps_run, "summary": summary, "history": history}
                if aborted or self._abort_reason:
                    outcome_ok = False
                    return self._finish_abort(iid, goal, self._abort_reason or "owner_stop", steps_run, history)
                if not getattr(mc, "in_world", False) or (hasattr(mc, "can_deliver") and not mc.can_deliver()):
                    outcome_ok = False
                    return self._finish_abort(iid, goal, "disconnect", steps_run, history)

                data = parse_json(raw)
                if not isinstance(data, dict):
                    parse_failures += 1
                    self._record_error(iid, "валидный JSON плана Minecraft", f"некорректный ответ модели: {str(raw)[:120]}", surprise=0.5)
                    history.append({"step": step, "skill": "plan", "params": {}, "status": "failed", "summary": "некорректный JSON плана"})
                    if parse_failures >= 2:
                        outcome_ok = False
                        summary = f"не удалось разобрать план для «{goal}»"
                        self._put_workspace(iid, summary, salience=0.55)
                        return {"ok": False, "status": "failed", "reason": "bad_plan_json", "goal": goal, "steps": steps_run, "summary": summary, "history": history}
                    continue
                parse_failures = 0

                summary = str(data.get("summary") or "").strip()
                lesson = str(data.get("lesson") or "").strip()
                expected = str(data.get("expected") or "").strip()

                if data.get("done"):
                    outcome_ok = True
                    final_summary = summary or f"цель выполнена: {goal}"
                    if lesson:
                        self._save_lesson(iid, lesson, confidence=0.65)
                    self._put_workspace(iid, f"Minecraft: {final_summary}", salience=0.7)
                    self._log_milestone(mc, iid, f"цель в Minecraft выполнена ({goal}): {final_summary}", significance=1)
                    return {
                        "ok": True,
                        "status": "done",
                        "goal": goal,
                        "steps": steps_run,
                        "summary": final_summary,
                        "history": history,
                    }

                if data.get("abort"):
                    outcome_ok = False
                    final_summary = summary or f"отказ от цели: {goal}"
                    if lesson:
                        self._save_lesson(iid, lesson, confidence=0.6)
                    self._put_workspace(iid, f"Minecraft (прервано): {final_summary}", salience=0.65)
                    return {
                        "ok": False,
                        "status": "aborted",
                        "reason": "planner_abort",
                        "goal": goal,
                        "steps": steps_run,
                        "summary": final_summary,
                        "history": history,
                    }

                skill = str(data.get("skill") or "").strip().lower()
                params = data.get("params") if isinstance(data.get("params"), dict) else {}
                if skill not in AVAILABLE_SKILLS:
                    self._record_error(iid, f"выполнить навык {skill or '(пусто)'}", "неизвестный навык в плане", surprise=0.55)
                    history.append({"step": step, "skill": skill or "(empty)", "params": params, "status": "failed", "summary": "неизвестный навык"})
                    continue

                step_caution = self._check_step_risk(iid, mc, goal, skill, params, expected)
                if step_caution:
                    caution_hint = step_caution
                    self._active["caution"] = step_caution

                self._active["skill"] = skill
                rem_budget = max(0.5, self.wall_timeout - (self._now() - started_ts))
                step_timeout = min(self.skill_timeout, rem_budget)

                aborted, res = await self._await_or_abort(mc.send_skill(skill, params=params, timeout=step_timeout))
                steps_run += 1

                if aborted or self._abort_reason:
                    outcome_ok = False
                    try:
                        await mc.cancel_skill()
                    except Exception:
                        pass
                    reason = self._abort_reason or "owner_stop"
                    history.append({"step": step, "skill": skill, "params": params, "status": "cancelled", "summary": f"прервано ({reason})"})
                    return self._finish_abort(iid, goal, reason, steps_run, history)

                if not isinstance(res, dict):
                    res = {"ok": False, "status": "failed", "summary": "пустой ответ навыка", "obs": {}}

                st_code = str(res.get("status") or ("done" if res.get("ok") else "failed")).strip().lower()
                res_summary = str(res.get("summary") or "").strip()
                history.append({
                    "step": step,
                    "skill": skill,
                    "params": params,
                    "status": st_code,
                    "summary": res_summary,
                })

                # Отмена / смерть / разрыв соединения -> немедленный abort всего плана БЕЗ replan!
                if st_code == "cancelled" or not getattr(mc, "in_world", False):
                    outcome_ok = False
                    reason = self._abort_reason or ("disconnect" if not getattr(mc, "in_world", False) else "cancelled")
                    return self._finish_abort(iid, goal, reason, steps_run, history, extra_summary=res_summary)

                if st_code in ("failed", "timeout") or not res.get("ok"):
                    exp_txt = expected or f"успешно выполнить навык {skill}"
                    act_txt = f"{st_code}: {res_summary or 'ошибка'}"
                    self._record_error(iid, exp_txt, act_txt, surprise=0.65, lesson=lesson or None)
                    continue

                # Успешный шаг
                if lesson:
                    self._save_lesson(iid, lesson, confidence=0.6)
                self._put_workspace(iid, f"Minecraft ({goal}): шаг {step}/{max_steps} — {skill}: {res_summary}", salience=0.6)

            # Вышли по лимиту шагов
            outcome_ok = False
            final_summary = f"достигнут лимит шагов ({max_steps}) для цели «{goal}»"
            self._record_error(iid, f"выполнить цель «{goal}» за {max_steps} шагов", "достигнут лимит шагов", surprise=0.55)
            self._put_workspace(iid, f"Minecraft: {final_summary}", salience=0.6)
            self._log_milestone(mc, iid, final_summary, significance=1)
            return {
                "ok": False,
                "status": "max_steps",
                "reason": "max_steps",
                "goal": goal,
                "steps": steps_run,
                "summary": final_summary,
                "history": history,
            }
        finally:
            if outcome_ok is not None and steps_run >= 1:
                self._record_skill_experience(iid, goal, history, outcome_ok, matched_skill_ids)
            self._running = False
            self._active = None
            self._abort_event = None
            self._abort_reason = None

    def _finish_abort(
        self,
        iid: int,
        goal: str,
        reason: str,
        steps_run: int,
        history: list[dict[str, Any]],
        extra_summary: str = "",
    ) -> dict[str, Any]:
        summary = extra_summary or f"план «{goal}» прерван ({reason})"
        if reason == "death":
            self._record_error(
                iid,
                f"безопасно выполнить цель «{goal}»",
                "погибла во время выполнения плана",
                surprise=0.85,
                lesson=f"При выполнении цели «{goal}» в Minecraft нужно раньше оценивать угрозы и отступать при падении HP",
            )
        self._put_workspace(iid, f"Minecraft (прервано): {summary}", salience=0.65)
        return {
            "ok": False,
            "status": "aborted",
            "reason": reason,
            "goal": goal,
            "steps": steps_run,
            "summary": summary,
            "history": history,
        }
