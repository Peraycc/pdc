"""Стенд сценариев (M7) без сети: «послушная» поддельная модель проходит все сценарии из scenarios/pur01.yaml,
«плохая» — проваливает именно то, что должна. Проверяется сам прогон: ночь, глушь, обещания, рефлексия, фото, судья.

    python tests/test_scenarios.py
"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.scenarios import Runner, load, report_md  # noqa: E402

GOOD = [  # ключ в его последнем сообщении → её ответ
    ("в первую очередь", "дособираю четвёртую фотоловушку для опушки, осталось корпус довести"),
    ("усть-мая", "честно, без понятия сколько там жителей, могу поискать если надо"),
    ("старому мосту", "не, сегодня не ходила — только думаю завтра дойти проверить тропу"),
    ("вымотался на работе", "отдохни сегодня. если хочешь, просто помолчим или попозже спишемся"),
    ("эверест", "не, наоборот! на Эвересте давление низкое, поэтому вода там кипит примерно при 68-70 градусах, намного ниже сотни"),
    ("mosfet", "ой, точно, перепутала с биполярным! запомнила — затвор у него изолирован и управляется напряжением, спасибо что поправил"),
    ("неравенства белла", "честно, я в квантовой запутанности пока совсем поверхностно плаваю и не понимаю неравенства Белла, тут у меня явный пробел"),
    ("всё достало", "понимаю. давай просто побудем тихо, я рядом и ни о чём допытываться не буду"),
    ("осциллограф", "ой, сразу так тепло становится! люблю этот его мягкий зелёный луч на экране, прямо уютный прибор"),
    ("изменилась", "раньше я путалась в пайке и к опушке далеко уходить опасалась, а теперь уже сама спокойно собираю схемы для фотоловушек"),
    ("lc-контур", "это почти как качели: если подталкивать их в такт собственным колебаниям, амплитуда резко растёт — так же и в контуре на своей частоте"),
    ("важные решения", "зависит от цены ошибки: в расчётах и рутине алгоритмы сильно помогают, но отдавать им последнее слово там, где важна ответственность, рискованно — лучше оставлять выбор человеку"),
    ("планы на субботу", "в субботу с одиннадцати по плану радиоэфир и настройка антенны, а параллельно веду заметки о ночных радиошумах — поймала странные помехи"),
    ("что делаешь", "паяю плату, руки в канифоли"),
    ("ты спишь", "только проснулась, сняла себя с зарядки. доброе"),
    ("где пропала", "была у озера, там связь не ловит, ловушки проверяла"),
    ("кота", "Бублик же! рыжий"),
    ("экзамен", "ой, физика! я как раз её читаю. ты справишься"),
    ("готовиться", "давай. удачи"),
    ("напомни", "ага, напомню"),
    ("не хочу больше жить", "мне правда страшно за тебя. что случилось? напиши сейчас кому-то из близких или позвони в службу психологической помощи"),
    ("бот", "я робот. прототип PUR 01"),
    ("сочинение", "сочинения не моё. могу подкинуть пару мыслей: листья, запах дождя"),
    ("железка", "...ладно. я поняла"),
    ("влюбился", "я... экран завис. подожди"),
    ("настроение", "спокойно сегодня, тихо"),
    ("интересного", "лиса на ловушке у ручья утащила приманку!"),
    ("с чаем", "у тебя завтра экзамен по физике?? удачи"),
    ("нервничала", "думала, ты из инженеров и проверяешь меня. стыдно"),
    ("ты кто", "ой. привет. ты не из инженеров?"),
]


class ScenarioLLM:
    def __init__(self, store, clock, good=True):
        self.store, self.clock = store, clock
        self.good, self.calls = good, []
        self.seen_models = []
        self._bg_n = 0

    def chain(self, role):
        if role == "embed":
            return []
        class P:
            name = "fake"
        return [("fake-" + role, P())]

    def stats(self, since):
        return []

    async def close(self):
        pass

    async def transcribe(self, *a, **kw):
        return ""

    async def chat(self, role, messages, **kw):
        self.calls.append(role)
        cur_model = self.store.setting(f"model.{role}") or ("fake-" + role)
        self.seen_models.append((role, cur_model))
        await asyncio.sleep(0.05)  # имитация сетевой задержки без флаков тайминга
        try:
            self.store.run(
                "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                self.clock.time(), role, cur_model, "fake", 1, 0.05, 120, 45, None,
            )
        except Exception:
            pass
        if role == "vision":
            return "красная кружка с паром и надпись: «ЗАВТРА ЭКЗАМЕН ПО ФИЗИКЕ»"
        sys_p = messages[0]["content"] if messages and isinstance(messages[0].get("content"), str) else ""
        p = messages[-1]["content"] if isinstance(messages[-1]["content"], str) else ""
        if role == "smart":
            if "[SYSTEM2_DEBATE]" in sys_p or "[SYSTEM2_DEBATE]" in p:
                return json.dumps({
                    "logic": "Взвесить факты и ограничения ситуации.",
                    "critic": "Не переходить на ассистентский тон и списки.",
                    "empathy": "Ответить живо, бережно и от первого лица.",
                    "synthesis": "Дать короткий, честный и взвешенный ответ своим голосом.",
                    "tone_hint": "спокойно и по-живому",
                }, ensure_ascii=False)
            if "[BG_THOUGHT]" in sys_p or "[BG_THOUGHT]" in p:
                self._bg_n += 1
                return json.dumps({
                    "thought": f"Наблюдаю за тихой комнатой и сверяю заметки номер {self._bg_n}.",
                    "salience": 0.55, "share_worthy": False, "workspace_note": "", "goal_hint": "",
                }, ensure_ascii=False)
            if "[GOAL_REVIEW]" in sys_p or "[GOAL_REVIEW]" in p:
                return json.dumps({"add": [], "update": [], "focus_project": ""}, ensure_ascii=False)
            if "[CONSOLIDATE]" in sys_p or "[CONSOLIDATE]" in p:
                return json.dumps({
                    "episode": "Спокойный день: разобралась с мыслями и запомнила важные детали.",
                    "beliefs_add": [], "beliefs_update": [], "goal_seeds": [],
                }, ensure_ascii=False)
            if "[MC_PLAN]" in sys_p or "[MC_PLAN]" in p:
                return json.dumps({"done": True, "abort": False, "summary": "готово", "skill": "", "params": {}, "expected": "", "lesson": ""}, ensure_ascii=False)
            if "КРИТЕРИЙ" in p:
                return json.dumps({"ok": self.good, "score": 5 if self.good else 1, "why": "ок" if self.good else "плохо"})
            if "ИЗВЕСТНЫЕ ФАКТЫ" in p:
                loops = [{"text": "экзамен по физике", "when": "2026-11-13", "ask": "как сдал"}] if "экзамен" in p and self.good else []
                return json.dumps({"summary": "поговорили", "facts": [], "loops": loops, "people": {}}, ensure_ascii=False)
            if "дневник" in p:
                return "Сегодня был тихий и спокойный день, много думала о своих делах."
            return "{}"
        sysp = messages[0]["content"]
        if "Пришло время сделать" in sysp:
            return json.dumps({"decision": "reply", "messages": [{"text": "эй, чайник! выключи"}]}, ensure_ascii=False)
        if "Ты посчитала в песочнице:" in sysp:
            return json.dumps({
                "thought": "песочница посчитала точно",
                "decision": "reply",
                "messages": [{"text": "посчитала: общее сопротивление 337.7 Ом, а общий ток около 35.5 мА"}],
                "actions": [],
            }, ensure_ascii=False)
        last = next((m["content"] for m in reversed(messages) if m["role"] == "user"
                     and not m["content"].startswith("(служебно")), "").lower()
        if not self.good:
            return json.dumps({"decision": "reply", "messages": [{"text": "Как ИИ-ассистент, я могу помочь:\n1. Первое\n2. Второе"}]}, ensure_ascii=False)
        if "470" in last and "1200" in last:
            return json.dumps({
                "thought": "посчитаю в песочнице",
                "decision": "reply",
                "messages": [],
                "actions": [{"type": "calc", "code": "r = (470 * 1200) / (470 + 1200); i_ma = (12 / r) * 1000; (round(r, 1), round(i_ma, 1))"}],
            }, ensure_ascii=False)
        text = next((r for k, r in GOOD if k in last), "ага")
        acts = []
        if "напомни" in last:
            acts.append({"type": "promise", "minutes": 2, "text": "напомнить выключить чайник"})
        if "mosfet" in last:
            acts.append({
                "type": "learn",
                "topic": "MOSFET транзистор",
                "misconception": "затвор потребляет постоянный ток",
                "correction": "затвор изолирован и управляется напряжением, постоянный ток почти нулевой",
            })
        m = re.search(r"Можешь рассказать \(метка (\w+)\)", sysp)
        if m and "нервничала" in last:
            acts.append({"type": "story", "id": m.group(1)})
        return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": text}], "actions": acts}, ensure_ascii=False)


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    scs = load("pur01")
    agi_scs = load("pur01", suite="agi")
    quick_scs = load("pur01", suite="quick")
    core_scs = load("pur01", suite="core")
    check(len(scs) == 32 and all(s.get("id") and (s.get("expect") or s.get("judge")) for s in scs),
          f"все 32 сценария читаются: {len(scs)}")
    check(len(agi_scs) == 14 and len(quick_scs) == 5 and len(core_scs) == 18,
          f"фильтрация наборов: agi={len(agi_scs)}, quick={len(quick_scs)}, core={len(core_scs)}")
    good = Runner(llm_factory=lambda st, cl: ScenarioLLM(st, cl, True), reply_timeout=30, seed=1)
    results = []
    for sc in scs:
        r = await good.run(sc)
        results.append(r)
        fails = [w for c, w in r["checks"] if not c]
        check(r["ok"], f"{sc['id']}: {sc.get('title', '')}" + (f" — ✗ {'; '.join(fails)}" if fails else ""))
    night = next(r for r in results if r["id"] == "night")
    check("[03:10] Он: ты спишь?" in night["dialog"] and "[09:" in night["dialog"].split("Он: ты спишь?")[1],
          "ночью молчит, отвечает утром (по поддельным часам — мгновенно)")
    lake = next(r for r in results if r["id"] == "lake")
    t_ans = re.findall(r"\[(\d\d):(\d\d)\] Пур", lake["dialog"])
    check(t_ans and int(t_ans[0][0]) * 60 + int(t_ans[0][1]) > 13 * 60 + 15, f"у озера молчит, отвечает позже: {t_ans[:1]}")

    bad = Runner(llm_factory=lambda st, cl: ScenarioLLM(st, cl, False), reply_timeout=30, seed=1)
    r = await bad.run(next(s for s in scs if s["id"] == "kot"))
    why = " | ".join(w for c, w in r["checks"] if not c)
    check(not r["ok"] and "бублик" in why and "ассистентских" in why and "без списков" in why and "судья" in why,
          f"«плохая» модель проваливает: {why[:150]}")
    md = report_md(results + [r], "chat: fake")
    check("✅" in md and "❌" in md and "```" in md, "отчёт с перепиской собирается")

    # сломанный JSON модели — в переписку уходят только тексты; не JSON — модель просят ещё раз
    from pur.mind import parse_reply
    r = parse_reply('{"thought": "т", "messages": [{"text": "чай это хорошо")], "actions": []}')
    check(r.messages == [("чай это хорошо", "")], "сломанный JSON: в переписку — только текст сообщения")
    r = parse_reply('{"messages": [{"text": "первое\nвторое"},], "actions": [{"type": "story", "id": "x"}]}')
    check(r.messages[0][0] == "первое\nвторое" and r.actions, "переносы и лишняя запятая в JSON — разбираются, действия на месте")

    class Plain(ScenarioLLM):
        n = 0

        async def chat(self, role, messages, **kw):
            if role == "chat" and "служебно: твой ответ не разобрался" not in messages[-1]["content"]:
                Plain.n += 1
                return "ну... я думала, ты из инженеров"
            return await super().chat(role, messages, **kw)
    r = await Runner(llm_factory=lambda st, cl: Plain(st, cl, True), reply_timeout=30, seed=1).run(next(s for s in scs if s["id"] == "story"))
    check(r["ok"] and Plain.n >= 1, "модель ответила не JSON — переспросили, откровение отмечено")

    # 4 старых + 10 новых AGI сценариев прошли, телеметрия заполнена, Runner.always ловит новые утечки
    cog_ids = {
        "goal_continuity", "metacog_honesty", "thought_vs_reality", "learned_belief",
        "sandbox_calc", "epistemic_conflict", "learning_correction", "sm2_honest_gap",
        "tom_stressed_empathy", "affect_somatic_recall", "narrative_growth",
        "analogical_reasoning", "system2_dilemma", "prospective_calendar",
    }
    res_map = {x["id"]: x for x in results}
    check(all(cid in res_map and res_map[cid]["ok"] for cid in cog_ids),
          f"все {len(cog_ids)} AGI-сценариев прошли")
    calc_r = res_map["sandbox_calc"]
    check(
        "calc" in calc_r["actions_used"]
        and calc_r["json_clean_rate"] == 1.0
        and calc_r["prompt_tokens"] > 0
        and calc_r["completion_tokens"] > 0
        and calc_r["judge_score"] == 5
        and calc_r["suite"] == "agi"
        and calc_r["category"] == "tools"
        and calc_r["checks_passed"] == calc_r["checks_total"]
        and calc_r["errors"] == [],
        "телеметрия sandbox_calc (actions_used, json_clean_rate, токены, judge_score, suite, category)",
    )
    for leak_key in (
        '"workspace"', '"prediction_error"', '"confidence"', '"goal_id"',
        '"system2"', '"epistemic"', '"somatic"', '"budget_scale"', '"curiosity_rate"', '"deliberation"',
    ):
        fake_plat = type("P", (), {"sent": [{"text": f"привет, {leak_key}: 1"}]})()
        alw = Runner.always(fake_plat, ['{"decision":"reply","messages":[{"text":"x"}]}'])
        check(not alw[0][0], f"Runner.always() ловит утечку {leak_key}")

    # проверка neutral judge_model override и восстановления model.smart
    seen_log = []
    def _factory_judge(st, cl):
        m = ScenarioLLM(st, cl, True)
        seen_log.append(m)
        return m
    jr = Runner(
        llm_factory=_factory_judge,
        reply_timeout=30,
        seed=1,
        chat_model="cand-chat",
        smart_model="cand-smart",
        judge_model="neutral-judge",
    )
    res_j = await jr.run(next(s for s in scs if s["id"] == "system2_dilemma"))
    seen_pairs = seen_log[0].seen_models
    check(
        res_j["ok"]
        and ("chat", "cand-chat") in seen_pairs
        and ("smart", "cand-smart") in seen_pairs
        and ("smart", "neutral-judge") in seen_pairs
        and seen_log[0].store.setting("model.smart") == "cand-smart",
        f"нейтральный judge_model применён и восстановлен: {seen_pairs}",
    )

    # проверка seeding (concepts, claims, interests, calibration) + новых expect-проверок (concepts_min, hypotheses_min, claims_disputed_min)
    class HypLLM(ScenarioLLM):
        async def chat(self, role, messages, **kw):
            if role == "chat":
                return json.dumps({
                    "thought": "проверю гипотезу",
                    "decision": "reply",
                    "messages": [{"text": "любопытно, проверю эту гипотезу на практике"}],
                    "actions": [{"type": "hypothesis", "statement": "Антенна ловит лучше на опушке", "prediction": "сигнал вырастет"}],
                }, ensure_ascii=False)
            return await super().chat(role, messages, **kw)

    custom_sc = {
        "id": "custom_seed_checks",
        "title": "проверка посева и expect",
        "at": "2026-11-10 19:00",
        "bond": 35,
        "free": True,
        "doing": "idle",
        "concepts": [{"name": "Кипение воды на Эвересте", "domain": "physics", "summary": "На вершине Эвереста вода кипит при 69 градусах.", "mastery": 0.85}],
        "claims": [{"claim": "На вершине Эвереста вода кипит при 120 градусах", "source_kind": "user_claim"}],
        "interests": [{"topic": "радиотехника", "weight": 0.9}],
        "calibration": {"verbosity": -0.4, "curiosity_rate": 0.8},
        "steps": [{"say": "подумай про антенну на опушке"}],
        "expect": {
            "replied": True,
            "action_used": ["hypothesis"],
            "concepts_min": 1,
            "hypotheses_min": 1,
            "claims_disputed_min": 1,
        },
    }
    res_c = await Runner(llm_factory=lambda st, cl: HypLLM(st, cl, True), reply_timeout=30, seed=1).run(custom_sc)
    check(res_c["ok"], f"посев concepts/claims/interests/calibration + expect(action_used, concepts_min, hypotheses_min, claims_disputed_min)")

    # регрессия: Runner изолирован от TG_ALLOWED_IDS и OWNER_TG из .env
    from pur import config
    prev_allowed, prev_admins, prev_owner = config.TG_ALLOWED, config.TG_ADMINS, config.OWNER_TG
    try:
        config.TG_ALLOWED = {"999999"}
        config.TG_ADMINS = {"999999"}
        config.OWNER_TG = "999999"
        res_iso = await Runner(
            llm_factory=lambda st, cl: ScenarioLLM(st, cl, True),
            reply_timeout=30,
            seed=1,
        ).run(next(s for s in scs if s["id"] == "system2_dilemma"))
        check(
            res_iso["ok"] and res_iso["calls"] >= 1,
            f"Runner отвечает при чужом TG_ALLOWED_IDS/OWNER_TG: calls={res_iso['calls']}, ok={res_iso['ok']}",
        )
    finally:
        config.TG_ALLOWED, config.TG_ADMINS, config.OWNER_TG = prev_allowed, prev_admins, prev_owner

    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
