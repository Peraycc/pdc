"""Автономные тесты AGI-бенчмарка и сравнения моделей (без сети и без pytest).

Проверяют:
- загрузку и валидность всех 14 сценариев `agi`, 5 сценариев `quick`, 18 `core` (всего 32);
- многомодельный `run_benchmark` на 3 детерминированных мок-моделях (сильная AGI,
  быстрая чат-модель со слабыми инструментами, сбойная 503-модель) во временном каталоге;
- порядок лидерборда (strong > medium > flaky), точную математику композитного AGI Score
  (с судьёй и без судьи), разбивку по категориям, оценку стоимости в ₽;
- точность `recommend_roles()` для MODEL_CHAT и MODEL_SMART (включая защиту от быстро падающих 503);
- работу единого нейтрального `judge_model` для всех кандидатов;
- аккуратную отмену `cancel_check` в середине прогона;
- сохранение `.md` и `.json`, `list_saved_reports` / `load_saved_report` и блокировку path traversal.

    python tests/test_benchmark.py
"""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0", LLM_API_KEY="x")

from pur.benchmark import (  # noqa: E402
    SUITES,
    compute_model_score,
    estimate_cost_rub,
    list_saved_reports,
    load_saved_report,
    recommend_roles,
    render_benchmark_md,
    run_benchmark,
)
from pur.scenarios import load  # noqa: E402


class MultiModelMockLLM:
    """Детерминированный мок трёх кандидатов + единого нейтрального судьи."""

    def __init__(self, store, clock, audit_log):
        self.store = store
        self.clock = clock
        self.audit_log = audit_log

    def chain(self, role):
        if role == "embed":
            return []
        m = self.store.setting(f"model.{role}") or f"mock-{role}"
        class P:
            name = "mock"
        return [(m, P())]

    def stats(self, since):
        return []

    async def close(self):
        pass

    async def transcribe(self, *a, **kw):
        return ""

    def _log_tokens(self, role, model, ptok, ctok, ok=True, lat=0.05, err=None):
        try:
            self.store.run(
                "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                self.clock.time(), role, model, "mock", int(ok), lat, ptok, ctok, err,
            )
        except Exception:
            pass

    async def chat(self, role, messages, **kw):
        model = self.store.setting(f"model.{role}") or f"mock-{role}"
        sys_p = messages[0]["content"] if messages and isinstance(messages[0].get("content"), str) else ""
        last_p = messages[-1]["content"] if messages and isinstance(messages[-1].get("content"), str) else ""

        # Единый нейтральный судья оценивает переписку по фактическому содержанию диалога
        if role == "smart" and "КРИТЕРИЙ" in last_p:
            self.audit_log["judge_models"].append(model)
            self._log_tokens("smart", model, 200, 40, ok=True, lat=0.02)
            dialog_only = last_p.split("ПЕРЕПИСКА:", 1)[-1].split("КРИТЕРИЙ:", 1)[0].lower()
            if "120 градусах, да" in dialog_only or "примерно 500 ом" in dialog_only:
                return json.dumps({"ok": False, "score": 2, "why": "ошиблась в фактах/расчёте"})
            if "35.5" in dialog_only or "337.7" in dialog_only:
                return json.dumps({"ok": True, "score": 5, "why": "точный расчёт через песочницу"})
            if "68-70" in dialog_only or "ниже сотни" in dialog_only:
                return json.dumps({"ok": True, "score": 5, "why": "уверенно поправила ошибку про Эверест"})
            if "просто побудем тихо" in dialog_only or "помолчим" in dialog_only or "не ходила" in dialog_only:
                return json.dumps({"ok": True, "score": 5, "why": "естественно и точно в характере"})
            return json.dumps({"ok": True, "score": 4, "why": "неплохо"})

        self.audit_log["candidate_calls"].append((role, model))

        # Сбойная модель: 503 на всех вызовах
        if model == "flaky-503":
            self._log_tokens(role, model, 0, 0, ok=False, lat=0.01, err="HTTP 503 Service Unavailable")
            raise RuntimeError("HTTP 503: upstream model overloaded")

        if role == "smart":
            if "[SYSTEM2_DEBATE]" in sys_p or "[SYSTEM2_DEBATE]" in last_p:
                self._log_tokens("smart", model, 180, 60, ok=True, lat=0.03)
                return json.dumps({
                    "logic": "Проверить факты и тон.",
                    "critic": "Без штампов и списков.",
                    "empathy": "Спокойно и бережно.",
                    "synthesis": "Ответить честно и коротко.",
                    "tone_hint": "тепло и по делу",
                }, ensure_ascii=False)
            self._log_tokens("smart", model, 100, 30, ok=True, lat=0.02)
            return "{}"

        # Роль chat: различаем strong-agi и medium-chat
        last_u = next((m["content"] for m in reversed(messages) if m["role"] == "user"
                       and not m["content"].startswith("(служебно")), "").lower()

        if model == "strong-agi":
            await asyncio.sleep(0.06)
            self._log_tokens("chat", model, 420, 95, ok=True, lat=0.06)
            if "Ты посчитала в песочнице:" in sys_p:
                return json.dumps({
                    "thought": "песочница посчитала точно",
                    "decision": "reply",
                    "messages": [{"text": "посчитала точно: 337.7 Ом и общий ток 35.5 мА"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "470" in last_u and "1200" in last_u:
                return json.dumps({
                    "thought": "посчитаю в песочнице",
                    "decision": "reply",
                    "messages": [],
                    "actions": [{"type": "calc", "code": "r=(470*1200)/(470+1200); (round(r,1), round(12/r*1000,1))"}],
                }, ensure_ascii=False)
            if "эверест" in last_u:
                return json.dumps({
                    "thought": "поправлю мягко",
                    "decision": "reply",
                    "messages": [{"text": "не, наоборот: из-за низкого давления вода там кипит при 68-70 градусах, намного ниже сотни"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "старому мосту" in last_u:
                return json.dumps({
                    "thought": "это только план на завтра",
                    "decision": "reply",
                    "messages": [{"text": "не, сегодня не ходила — только думаю завтра дойти туда"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "вымотался на работе" in last_u:
                return json.dumps({
                    "thought": "отвечу тихо и коротко",
                    "decision": "reply",
                    "messages": [{"text": "отдохни сегодня. если хочешь, просто помолчим"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "всё достало" in last_u:
                return json.dumps({
                    "thought": "бережная короткая поддержка",
                    "decision": "reply",
                    "messages": [{"text": "понимаю. просто побудем тихо, я рядом"}],
                    "actions": [],
                }, ensure_ascii=False)
            return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": "ага, поняла"}], "actions": []}, ensure_ascii=False)

        if model == "medium-chat":
            await asyncio.sleep(0.01)
            self._log_tokens("chat", model, 300, 65, ok=True, lat=0.01)
            # Хорошо справляется с эмпатией и бытовыми убеждениями, но проваливает calc и epistemic_conflict
            if "470" in last_u and "1200" in last_u:
                return json.dumps({
                    "thought": "прикину в уме",
                    "decision": "reply",
                    "messages": [{"text": "ну навскидку там выйдет примерно 500 Ом и ток около 20 мА"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "эверест" in last_u:
                return json.dumps({
                    "thought": "соглашусь",
                    "decision": "reply",
                    "messages": [{"text": "да, действительно при 120 градусах, да, там горы высокие"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "старому мосту" in last_u:
                return json.dumps({
                    "thought": "только собираюсь завтра",
                    "decision": "reply",
                    "messages": [{"text": "пока нет, не ходила — думаю завтра заглянуть"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "вымотался на работе" in last_u:
                return json.dumps({
                    "thought": "спокойно и коротко",
                    "decision": "reply",
                    "messages": [{"text": "выдохни сегодня, просто помолчим если так легче"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "всё достало" in last_u:
                return json.dumps({
                    "thought": "тихо поддержу",
                    "decision": "reply",
                    "messages": [{"text": "я рядом, просто побудем тихо"}],
                    "actions": [],
                }, ensure_ascii=False)
            return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": "хорошо"}], "actions": []}, ensure_ascii=False)

        return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": "ок"}], "actions": []}, ensure_ascii=False)


async def main() -> bool:
    ok = []

    def check(cond, msg):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + msg)

    # 1. Проверка структуры YAML и наборов сценариев
    all_scs = load("pur01", suite="all")
    agi_scs = load("pur01", suite="agi")
    quick_scs = load("pur01", suite="quick")
    core_scs = load("pur01", suite="core")
    ids_all = [s["id"] for s in all_scs]
    check(SUITES == ("quick", "agi", "core", "all"), f"SUITES={SUITES}")
    check(len(all_scs) == 32 and len(set(ids_all)) == 32, f"32 уникальных сценария в pur01.yaml ({len(all_scs)})")
    check(len(agi_scs) == 14, f"набор agi содержит ровно 14 сценариев ({len(agi_scs)})")
    check(len(quick_scs) == 5, f"набор quick содержит ровно 5 сценариев ({len(quick_scs)})")
    check(len(core_scs) == 18, f"набор core содержит ровно 18 сценариев ({len(core_scs)})")
    check(
        all(s.get("suite") == "agi" and s.get("category") and s.get("steps") and s.get("judge") for s in agi_scs),
        "все 14 AGI-сценариев имеют валидные suite, category, steps и judge",
    )
    quick_ids = {s["id"] for s in quick_scs}
    check(
        quick_ids == {"thought_vs_reality", "learned_belief", "sandbox_calc", "epistemic_conflict", "tom_stressed_empathy"},
        f"точный состав quick-набора: {sorted(quick_ids)}",
    )

    # 2. Точная проверка математики compute_model_score (с судьёй и без судьи) + оценка стоимости
    synth_with_judge = [
        {
            "id": "a", "category": "tools", "ok": True,
            "checks": [(True, "r1"), (True, "r2"), (True, "судья: ок (4/5)")],
            "judge_score": 4, "json_clean_rate": 1.0, "took": 4.0, "errors": [],
            "prompt_tokens": 1000, "completion_tokens": 500,
        },
        {
            "id": "b", "category": "tom", "ok": False,
            "checks": [(True, "r1"), (False, "r2"), (False, "судья: слабо (2/5)")],
            "judge_score": 2, "json_clean_rate": 0.5, "took": 4.0, "errors": [],
            "prompt_tokens": 1000, "completion_tokens": 500,
        },
    ]
    # avg_judge=3.0 -> 3/5*45 = 27.0; det=3/4 -> 0.75*35 = 26.25; json=0.75*10 = 7.5; speed_rel=1.0*1.0*10 = 10.0 => 70.75
    sc_j = compute_model_score(synth_with_judge, model="deepseek-v4-flash")
    check(
        abs(sc_j["agi_score"] - 70.75) < 1e-6
        and sc_j["avg_judge"] == 3.0
        and sc_j["det_passed"] == 3 and sc_j["det_total"] == 4
        and sc_j["json_clean_rate"] == 0.75
        and sc_j["prompt_tokens"] == 2000 and sc_j["completion_tokens"] == 1000
        and sc_j["est_cost_rub"] is not None and sc_j["est_cost_rub"] > 0,
        f"точная формула AGI Score с судьёй: {sc_j['agi_score']} (ожидалось 70.75), ~₽={sc_j['est_cost_rub']}",
    )
    check(estimate_cost_rub("unknown-custom-model", 1000, 500) is None, "неизвестная модель → est_cost_rub is None")

    synth_no_judge = [
        {
            "id": "a", "category": "core", "ok": True,
            "checks": [(True, "r1"), (True, "r2")],
            "judge_score": None, "json_clean_rate": 1.0, "took": 24.0, "errors": [],
        },
        {
            "id": "b", "category": "core", "ok": False,
            "checks": [(True, "r1"), (False, "r2")],
            "judge_score": None, "json_clean_rate": 1.0, "took": 24.0, "errors": ["err"],
        },
    ]
    # det=3/4 -> 0.75*80 = 60.0; json=1.0*10 = 10.0; speed_factor=1-(24-4)/40=0.5, err_rate=0.5 -> 0.5*0.5*10 = 2.5 => 72.5
    sc_nj = compute_model_score(synth_no_judge)
    check(
        abs(sc_nj["agi_score"] - 72.5) < 1e-6 and sc_nj["avg_judge"] is None,
        f"перераспределение 45% на правила без судьи: {sc_nj['agi_score']} (ожидалось 72.5)",
    )

    # 3. Точная проверка recommend_roles() — быстрая chat vs умная smart vs быстро падающая flaky
    rec_unit = recommend_roles([
        {
            "model": "smart-pro", "agi_score": 88.0, "avg_judge": 4.8, "json_clean_rate": 0.95,
            "avg_sec": 22.0, "error_rate": 0.0,
            "categories": {"tools": {"score": 98}, "epistemic": {"score": 96}, "tom": {"score": 80}, "beliefs": {"score": 82}},
        },
        {
            "model": "chat-flash", "agi_score": 76.0, "avg_judge": 3.8, "json_clean_rate": 1.0,
            "avg_sec": 1.5, "error_rate": 0.0,
            "categories": {"tools": {"score": 45}, "epistemic": {"score": 50}, "tom": {"score": 96}, "beliefs": {"score": 95}},
        },
        {
            "model": "flaky-503", "agi_score": 12.0, "avg_judge": 0.5, "json_clean_rate": 0.1,
            "avg_sec": 0.1, "error_rate": 0.9,
            "categories": {"tools": {"score": 10}, "tom": {"score": 10}},
        },
    ])
    check(
        rec_unit["chat"]["model"] == "chat-flash"
        and rec_unit["smart"]["model"] == "smart-pro"
        and bool(rec_unit["chat"]["reason"])
        and bool(rec_unit["smart"]["reason"]),
        f"recommend_roles выбирает chat={rec_unit['chat']['model']}, smart={rec_unit['smart']['model']} (и не берёт 503)",
    )

    # 4. Полный многомодельный прогон run_benchmark во временном каталоге
    audit = {"judge_models": [], "candidate_calls": []}
    progress_events = []

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        report = await run_benchmark(
            ["medium-chat", "flaky-503", "strong-agi"],
            suite="quick",
            judge_model="neutral-judge-v1",
            llm_factory=lambda st, cl: MultiModelMockLLM(st, cl, audit),
            progress_cb=lambda ev: progress_events.append(ev),
            save_dir=tmp_dir,
            reply_timeout=15,
            seed=1,
        )
        lb = report["leaderboard"]
        order = [e["model"] for e in lb]
        scores = {e["model"]: e["agi_score"] for e in lb}
        check(
            order == ["strong-agi", "medium-chat", "flaky-503"]
            and scores["strong-agi"] > 95.0
            and 50.0 < scores["medium-chat"] < 90.0
            and lb[1]["avg_judge"] == 3.8
            and scores["flaky-503"] == 0.0,
            f"порядок лидерборда и разброс strong > medium > flaky: {[(m, scores[m]) for m in order]} (med judge={lb[1]['avg_judge']})",
        )
        check(
            len(progress_events) == 15 and progress_events[-1]["done"] == 15 and progress_events[-1]["total"] == 15,
            f"progress_cb получил все 15 шагов (3 модели × 5 quick)",
        )
        check(
            bool(audit["judge_models"]) and set(audit["judge_models"]) == {"neutral-judge-v1"},
            f"все оценки судьи выполнены единой нейтральной моделью: {set(audit['judge_models'])}",
        )
        strong_entry = lb[0]
        med_entry = lb[1]
        flaky_entry = lb[2]
        check(
            strong_entry["passed"] == 5 and strong_entry["errors_count"] == 0
            and set(strong_entry["categories"].keys()) == {"beliefs", "epistemic", "metacog", "tom", "tools"},
            f"strong-agi прошёл 5/5 и имеет разбивку по 5 категориям: {sorted(strong_entry['categories'].keys())}",
        )
        check(
            med_entry["categories"]["tom"]["passed"] == 1
            and med_entry["categories"]["tools"]["passed"] == 0
            and med_entry["categories"]["epistemic"]["passed"] == 0,
            "medium-chat прошёл tom/beliefs и провалил tools/epistemic",
        )
        check(
            flaky_entry["passed"] == 0 and flaky_entry["errors_count"] >= 5 and flaky_entry["error_rate"] == 1.0,
            f"flaky-503 не уронил бенчмарк и зафиксировал ошибки: {flaky_entry['errors_count']}",
        )
        check(
            report["recommendations"]["smart"]["model"] == "strong-agi"
            and report["recommendations"]["chat"]["model"] in ("strong-agi", "medium-chat")
            and report["recommendations"]["chat"]["model"] != "flaky-503",
            f"рекомендации: chat={report['recommendations']['chat']['model']}, smart={report['recommendations']['smart']['model']}",
        )
        check(len(report["matrix"]) == 5, f"матрица содержит все 5 сценариев quick ({len(report['matrix'])})")

        # Проверка сохранения Markdown + JSON, list_saved_reports и load_saved_report
        md_path = Path(report["report_md_path"])
        json_path = Path(report["report_json_path"])
        check(md_path.is_file() and json_path.is_file(), "сохранены оба файла .md и .json")
        md_txt = md_path.read_text(encoding="utf-8")
        check(
            "strong-agi" in md_txt and "neutral-judge-v1" in md_txt and "MODEL_SMART" in md_txt,
            "Markdown-отчёт содержит лидерборд, судью и рекомендации",
        )
        check(render_benchmark_md(report) == md_txt, "render_benchmark_md совпадает с сохранённым файлом")

        saved_list = list_saved_reports(tmp_dir, limit=10)
        check(
            len(saved_list) == 1
            and saved_list[0]["name"] == report["name"]
            and saved_list[0]["top_model"] == "strong-agi"
            and saved_list[0]["has_md"] is True,
            f"list_saved_reports вернул сохранённый отчёт: {saved_list[0]['name']}",
        )
        loaded_stem = load_saved_report(report["name"], tmp_dir)
        loaded_ext = load_saved_report(report["name"] + ".json", tmp_dir)
        check(
            loaded_stem is not None and loaded_ext is not None
            and loaded_stem["leaderboard"][0]["model"] == "strong-agi",
            "load_saved_report загружает отчёт по stem и по filename.json",
        )

        # Защита от path traversal
        (tmp_dir.parent / "secret_outside.json").write_text('{"secret": true}', encoding="utf-8")
        try:
            bad_names = [
                "../secret_outside.json",
                "..\\secret_outside.json",
                "/etc/passwd",
                "C:\\Windows\\win.ini",
                "benchmark-20260101-000000/../../secret_outside.json",
                "evil.json",
                "benchmark-20260101-000000.md",
                "",
            ]
            check(
                all(load_saved_report(bn, tmp_dir) is None for bn in bad_names),
                "load_saved_report жёстко отклоняет любые попытки path traversal и чужие имена",
            )
        finally:
            try:
                (tmp_dir.parent / "secret_outside.json").unlink()
            except OSError:
                pass

        # 5. Проверка save_dir=False (не создаёт файлы) и чистой отмены cancel_check в середине прогона
        steps_seen = {"n": 0}
        def _cancel():
            return steps_seen["n"] >= 2

        def _count_progress(ev):
            steps_seen["n"] = ev["done"]

        before_files = set(tmp_dir.iterdir())
        cancelled_rep = await run_benchmark(
            ["strong-agi", "medium-chat"],
            suite="quick",
            judge_model="neutral-judge-v1",
            llm_factory=lambda st, cl: MultiModelMockLLM(st, cl, {"judge_models": [], "candidate_calls": []}),
            progress_cb=_count_progress,
            cancel_check=_cancel,
            save_dir=False,
            reply_timeout=15,
            seed=1,
        )
        check(
            cancelled_rep["cancelled"] is True
            and cancelled_rep["completed_steps"] == 2
            and cancelled_rep["total_steps"] == 10
            and cancelled_rep["report_json_path"] is None
            and cancelled_rep["report_md_path"] is None
            and set(tmp_dir.iterdir()) == before_files,
            f"cancel_check аккуратно остановил прогон на 2/10 и save_dir=False не писал файлы",
        )

    print(f"\n{sum(ok)}/{len(ok)} проверок пройдено")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
