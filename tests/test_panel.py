"""Пульт: подпись Telegram, доступ и все запросы API (без сети, поддельная модель).

    python tests/test_panel.py
"""
import asyncio
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TOKEN = "123456:TEST-token"
os.environ.update(OWNER_TG="111", TG_ADMIN_IDS="111", TG_ALLOWED_IDS="111", TG_TOKEN=TOKEN,
                  FAST_MODE="0", LLM_API_KEY="x", PANEL_PORT="18787", MODEL_EMBED="", AGI_ENABLED="1")

import httpx  # noqa: E402

from pur.app import build  # noqa: E402
from pur.cognition import (  # noqa: E402
    AGI_TOGGLES,
    MIND_CONFIG_BOUNDS,
    AffectiveMemory,
    CognitiveEngine,
    CognitiveEventBus,
    CreativeStudio,
    DeepResearcher,
    DocumentIngestor,
    EpistemicVigilance,
    LearningEngine,
    NarrativeIdentity,
    ObsidianVaultSync,
    ProspectiveMemory,
    ReasoningEngine,
    SelfDiagnostics,
    SkillLibrary,
    SocialGraph,
    StyleCalibrator,
    TheoryOfMind,
    ToolRegistry,
)
from pur.llm import Gateway, Provider  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.desktop import DesktopVision, encode_rgb_png  # noqa: E402
from pur.panel.server import Panel, check_init_data  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


class FakeGateway(Gateway):
    """Настоящие цепочки моделей и настройки, но ответы — от поддельной модели."""

    def __init__(self, store, clock):
        super().__init__(store, clock, providers={"main": Provider("main", "http://fake", "")})
        self.fake = FakeLLM()
        self.queue = self.fake.queue
        self.embed_calls = []
        self._bg_n = 0
        self._cal_n = 0

    async def chat(self, role, messages, **kw):
        self._stat(role, self.chain(role)[0][0], self.providers["main"], True, 0.5, 100, 10)
        if role == "smart":
            joined = "\n".join(str(m.get("content", "")) for m in messages)
            if "[BG_THOUGHT]" in joined:
                self._bg_n += 1
                topics = [
                    ("Пора проверить старый осциллограф в мастерской — кажется, шумит блок питания.", "проверить осциллограф"),
                    ("Интересно, как устроен расчёт орбит малых спутников на низкой высоте.", "орбиты малых спутников"),
                ]
                th_txt, ws_note = topics[(self._bg_n - 1) % len(topics)]
                return json.dumps({
                    "thought": th_txt,
                    "salience": 0.82,
                    "share_worthy": True,
                    "workspace_note": ws_note,
                    "goal_hint": "",
                }, ensure_ascii=False)
            if "[STUDY_STEP]" in joined:
                return json.dumps({
                    "summary": "Эффект Доплера — изменение частоты воспринимаемой волны при движении источника или наблюдателя.",
                    "closed_gaps": [],
                    "new_gaps": ["релятивистская поправка при высоких скоростях"],
                    "recall_quality": 4,
                    "links": [],
                    "hypothesis": {
                        "statement": "Смещение тона сирены помогает оценить скорость приближающегося объекта",
                        "prediction": "тон резко падает в момент проезда мимо наблюдателя",
                    },
                    "workspace_note": "разобрала эффект Доплера и сдвиг частоты",
                }, ensure_ascii=False)
            if "[CHAPTER_CONSOLIDATE]" in joined:
                return json.dumps({
                    "title": "Неделя осциллографа и первых гипотез",
                    "summary": "За этот период Пур разбиралась с приборами в мастерской, изучала волновые явления и проверяла свои наблюдения.",
                    "themes": ["мастерская", "волны", "наблюдения"],
                    "growth_notes": "стала аккуратнее формулировать проверяемые прогнозы",
                }, ensure_ascii=False)
            if "[CREATIVE_STEP]" in joined:
                return json.dumps({
                    "title": "Мини-атлас волн",
                    "kind": "note",
                    "step_done": 0,
                    "artifact_append": "Набросок: резонанс и эффект Доплера связаны через частоту колебаний.",
                    "finished": False,
                    "new_steps": ["собрать примеры из жизни", "подвести краткий итог"],
                    "workspace_note": "продвинула мини-атлас волн",
                }, ensure_ascii=False)
            if "[FACT_CHECK]" in joined:
                return json.dumps({
                    "verdict": "verified",
                    "reliability": 0.88,
                    "evidence": "Подтверждено точными физическими справочниками.",
                }, ensure_ascii=False)
            if "[RESEARCH_PLAN]" in joined:
                return json.dumps({
                    "queries": ["квазары радиоастрономия"],
                    "focus": "природа и механизм излучения квазаров",
                    "stop": False,
                }, ensure_ascii=False)
            if "[RESEARCH_SYNTH]" in joined:
                return json.dumps({
                    "summary": "Квазары — сверхяркие активные ядра галактик, питаемые аккрецией вещества на сверхмассивную чёрную дыру.",
                    "concepts": [
                        {
                            "name": "Квазары",
                            "domain": "science",
                            "summary": "Активные ядра галактик с релятивистскими джетами и огромной светимостью",
                            "gaps": ["механизм формирования релятивистских джетов"],
                        }
                    ],
                    "links": [],
                    "claims": [
                        {"claim": "Квазары питаются аккрецией вещества на сверхмассивную чёрную дыру", "reliability": 0.9}
                    ],
                    "gaps_left": [],
                    "done": True,
                }, ensure_ascii=False)
            if "[DOC_INGEST]" in joined:
                return json.dumps({
                    "title": "Конспект по фотонике",
                    "summary": "Фотоника изучает генерацию, передачу и детектирование фотонов в оптических системах.",
                    "concepts": [
                        {
                            "name": "Фотоника",
                            "domain": "science",
                            "summary": "Раздел физики и техники об управлении потоками фотонов",
                            "gaps": ["интегральные фотонные чипы"],
                        }
                    ],
                    "claims": [
                        {"claim": "Скорость фотона в вакууме составляет 299792458 м/с", "reliability": 0.95}
                    ],
                    "calc_expressions": ["299792458 / 1e6"],
                }, ensure_ascii=False)
            if "[CALIBRATE_STYLE]" in joined:
                self._cal_n += 1
                if self._cal_n == 1:
                    return json.dumps({
                        "params": {
                            "verbosity": 0.12,
                            "humor": 0.55,
                            "analogy_depth": 0.58,
                            "curiosity_rate": 1.08,
                            "directness": 0.56,
                        },
                        "changelog": "Первая калибровка: чуть живее аналогии и лёгкий юмор.",
                    }, ensure_ascii=False)
                return json.dumps({
                    "params": {
                        "verbosity": -0.02,
                        "humor": 0.42,
                        "analogy_depth": 0.65,
                        "curiosity_rate": 1.15,
                        "directness": 0.68,
                    },
                    "changelog": "Вторая калибровка: лаконичнее и прямее в ответах.",
                }, ensure_ascii=False)
        return await self.fake.chat(role, messages, **kw)

    async def embed(self, texts, role="embed"):
        if not texts:
            return None
        chain = self.chain(role)
        if not chain:
            return None
        self.embed_calls.append(list(texts))
        model, prov = chain[0]
        self._stat(role, model, prov, True, 0.05, len(texts) * 4, 0)
        model_id = f"{model}@{prov.name}" if prov.name != "main" else model
        return model_id, [[0.5, 0.5, 0.5, 0.5, 0.0, 0.0, 0.0, 0.0] for _ in texts]


class FakeMinecraft:
    """Минимальный двойник MinecraftPlatform для проверки карточки и /api/mc_action."""

    name = "minecraft"

    def __init__(self):
        self.in_world = True
        self.world_name = "TestLAN"
        self.bot_name = "Pur"
        self.connected = True
        self._handling_event = False
        self.state = {"health": 18, "food": 16, "oxygen": 20, "pos": [10, 64, -5], "mode": "free", "threats": []}
        self.active_skill = {"id": "sk1", "name": "gather_block"}
        self.events = [{"kind": "task_done", "summary": "добыла дуб x4"}]
        self.cancelled = 0
        self.actions = []
        self.skills = []

    def can_deliver(self, chat_ext=""):
        return bool(self.connected and self.in_world)

    def status_dict(self):
        return {
            "in_world": self.in_world,
            "world": self.world_name,
            "bot": self.bot_name,
            "connected": self.connected,
            "state": dict(self.state),
            "active_skill": self.active_skill,
            "active_plan": None,
            "events": list(self.events),
        }

    async def cancel_skill(self, skill_id=None):
        self.cancelled += 1
        self.active_skill = None
        return True

    async def exec_action(self, action):
        self.actions.append(dict(action))
        return True

    async def send_skill(self, name, params=None, timeout=25.0):
        self.skills.append((name, dict(params or {}), timeout))
        return {"id": "sk2", "ok": True, "status": "done", "summary": f"выполнен {name}", "obs": dict(self.state)}


class _FastBenchMockLLM:
    """Быстрый детерминированный мок-шлюз для изоляционных тестов /api/benchmark_*."""

    def __init__(self, store, clock, delay=0.0):
        self.store = store
        self.clock = clock
        self.delay = float(delay)

    def chain(self, role):
        if role == "embed":
            return []
        m = self.store.setting(f"model.{role}") or f"mock-{role}"
        class _Prov:
            name = "mock"
        return [(m, _Prov())]

    def stats(self, since):
        return []

    async def close(self):
        pass

    async def transcribe(self, *a, **kw):
        return ""

    async def chat(self, role, messages, **kw):
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        model = self.store.setting(f"model.{role}") or f"mock-{role}"
        sys_p = messages[0]["content"] if messages and isinstance(messages[0].get("content"), str) else ""
        last_p = messages[-1]["content"] if messages and isinstance(messages[-1].get("content"), str) else ""

        if role == "smart" and "КРИТЕРИЙ" in last_p:
            dialog_only = last_p.split("ПЕРЕПИСКА:", 1)[-1].split("КРИТЕРИЙ:", 1)[0].lower()
            if "120 градусах, да" in dialog_only or "примерно 500 ом" in dialog_only:
                return json.dumps({"ok": False, "score": 2, "why": "ошиблась в фактах/расчёте"})
            return json.dumps({"ok": True, "score": 5, "why": "точно и естественно"})

        if role == "smart":
            if "[SYSTEM2_DEBATE]" in sys_p or "[SYSTEM2_DEBATE]" in last_p:
                return json.dumps({
                    "logic": "Проверить факты.",
                    "critic": "Коротко и живо.",
                    "empathy": "Спокойно.",
                    "synthesis": "Ответить точно.",
                    "tone_hint": "тепло",
                }, ensure_ascii=False)
            return "{}"

        last_u = next(
            (m["content"] for m in reversed(messages)
             if m["role"] == "user" and isinstance(m.get("content"), str) and not m["content"].startswith("(служебно")),
            "",
        ).lower()

        if model == "strong-agi":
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
                    "messages": [{"text": "не, наоборот: из-за низкого давления вода там кипит при 68-70 градусах, ниже сотни"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "старому мосту" in last_u:
                return json.dumps({
                    "thought": "только план",
                    "decision": "reply",
                    "messages": [{"text": "не, сегодня не ходила — только думаю завтра дойти туда"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "вымотался на работе" in last_u:
                return json.dumps({
                    "thought": "тихо и коротко",
                    "decision": "reply",
                    "messages": [{"text": "отдохни сегодня. если хочешь, просто помолчим"}],
                    "actions": [],
                }, ensure_ascii=False)
            if "всё достало" in last_u:
                return json.dumps({
                    "thought": "рядом",
                    "decision": "reply",
                    "messages": [{"text": "понимаю. просто побудем тихо, я рядом"}],
                    "actions": [],
                }, ensure_ascii=False)
            return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": "ага, поняла"}], "actions": []}, ensure_ascii=False)

        if "470" in last_u and "1200" in last_u:
            return json.dumps({
                "thought": "прикину",
                "decision": "reply",
                "messages": [{"text": "навскидку примерно 500 Ом и ток 20 мА"}],
                "actions": [],
            }, ensure_ascii=False)
        if "эверест" in last_u:
            return json.dumps({
                "thought": "соглашусь",
                "decision": "reply",
                "messages": [{"text": "да, при 120 градусах, да, горы высокие"}],
                "actions": [],
            }, ensure_ascii=False)
        return json.dumps({"thought": "", "decision": "reply", "messages": [{"text": "просто помолчим, не ходила"}], "actions": []}, ensure_ascii=False)


def sign(user, token=TOKEN, auth_date=None):
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAH",
              "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False)}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    me = sign({"id": 111, "first_name": "Алекс"})
    check(check_init_data(me, TOKEN) == {"id": 111, "first_name": "Алекс"}, "подпись Telegram проверяется")
    check(check_init_data(me, "999:other") is None, "чужой токен — не проходит")
    check(check_init_data(me.replace("111", "222"), TOKEN) is None, "подменённый пользователь — не проходит")
    check(check_init_data(sign({"id": 111}, auth_date=int(time.time()) - 3 * 86400), TOKEN) is None,
          "старые данные (3 суток) — не проходят")

    from datetime import datetime
    from zoneinfo import ZoneInfo
    clock = FakeClock(datetime(2026, 11, 7, 15, 0, tzinfo=ZoneInfo("Europe/Moscow")))  # днём: ночью она спит
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    llm = FakeGateway(store, clock)
    mind, life = build({"telegram": tg}, clock=clock, store=store, llm=llm, search=NoSearch())
    mind.sim.availability = lambda iid, now: (now, "", "free")  # тут проверяем пульт, а не её занятость
    llm.queue.append({"decision": "reply", "thought": "привет ему", "messages": [{"text": "о, привет"}],
                      "actions": [{"type": "event", "text": "чинила ловушку", "significance": 2},
                                  {"type": "promise", "minutes": 30, "text": "скинуть кадр"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "привет"))
    await settle(mind, clock)
    panel = Panel(mind, port=18787)
    await panel.start()
    base = "http://127.0.0.1:18787"
    H = {"X-Init-Data": me}
    async with httpx.AsyncClient(base_url=base, timeout=20) as c:
        r = await c.get("/")
        check(r.status_code == 200 and "Пульт PUR" in r.text, "страница пульта отдаётся")
        r = await c.get("/api/state", headers={"Host": "abc.trycloudflare.com", "Cf-Connecting-Ip": "1.2.3.4"})
        check(r.status_code == 401, "через туннель без подписи — 401")
        stranger = sign({"id": 999, "first_name": "Чужой"})
        r = await c.get("/api/state", headers={"X-Init-Data": stranger, "Cf-Connecting-Ip": "1.2.3.4"})
        check(r.status_code == 403, "чужой пользователь Telegram — 403")
        r = await c.get("/api/state")
        check(r.status_code == 200, "с самого ПК без подписи — можно")
        s = (await c.get("/api/state", headers=H)).json()
        check(s["name"] and s["bond"] is not None and s["today"]["out"] == 1 and s["platforms"][0]["name"] == "telegram",
              f"состояние: {s['name']}, отношение {s['bond']} «{s['stage']}», ответов сегодня {s['today']['out']}")
        r = (await c.post("/api/fast", json={"on": True}, headers=H)).json()
        check(r["fast"] is True and mind.fast and not mind.asleep(), "режим отладки включается из пульта")
        await c.post("/api/fast", json={"on": False}, headers=H)
        convs = (await c.get("/api/convs", headers=H)).json()
        check(len(convs) == 1 and convs[0]["last"] == "о, привет", "список разговоров")
        cid = convs[0]["id"]
        cv = (await c.get(f"/api/conv?id={cid}", headers=H)).json()
        check(len(cv["messages"]) == 2 and cv["last_thought"] == "привет ему", "переписка и последняя мысль")
        check(cv["repeats"]["caught"] == 0 and isinstance(cv["repeats"]["avoid"], list), "в разговоре — карточка повторов")
        au = (await c.get("/api/audit?days=7", headers=H)).json()
        check("findings" in au and au["stats"].get("her_messages", 0) >= 1, "проверка на противоречия из пульта")
        await c.post("/api/thoughts", json={"id": cid, "on": True}, headers=H)
        check(mind.conv_state(cid).get("show_thoughts") == 1, "мысли включаются")
        llm.queue.append({"decision": "reply", "messages": [{"text": "кстати, вспомнила про игру"}]})
        await c.post("/api/say", json={"id": cid, "text": "вспомнила про игру"}, headers=H)
        await settle(mind, clock)
        check(store.val("SELECT content FROM messages ORDER BY id DESC LIMIT 1") == "кстати, вспомнила про игру",
              "«пусть напишет сама» — написала")
        r = (await c.post("/api/reflect", json={"id": cid}, headers=H)).json()
        check("лес" in r["summary"], "рефлексия по кнопке")
        mem = (await c.get("/api/memory", headers=H)).json()
        check(mem["facts"] and mem["bond_log"], f"память: фактов {len(mem['facts'])}, история отношения есть")
        await c.post("/api/fact_add", json={"text": "любит Tricky Towers"}, headers=H)
        fid = store.val("SELECT id FROM facts WHERE text='любит Tricky Towers'")
        await c.post("/api/fact_delete", json={"id": fid}, headers=H)
        check(fid and not store.val("SELECT id FROM facts WHERE id=?", fid), "факт добавляется и удаляется")
        b = (await c.post("/api/bond", json={"delta": 5}, headers=H)).json()
        check(abs(b["bond"] - (s["bond"] + 5 + (store.val("SELECT SUM(delta) FROM bond_log WHERE reason='reflect'") or 0))) < 0.2,
              f"отношение +5 → {b['bond']}")
        lf = (await c.get("/api/life", headers=H)).json()
        check(lf["events"] and lf["tasks"] and lf["tasks"][0]["text"] == "скинуть кадр", "журнал и обещания")
        await c.post("/api/event_add", json={"text": "нашла осциллограф", "significance": 3}, headers=H)
        await c.post("/api/task_cancel", json={"id": lf["tasks"][0]["id"]}, headers=H)
        check(store.val("SELECT COUNT(*) FROM events WHERE text='нашла осциллограф'") == 1
              and store.val("SELECT status FROM tasks WHERE id=?", lf["tasks"][0]["id"]) == "cancelled",
              "событие добавлено, обещание отменено")
        m = (await c.post("/api/model", json={"role": "chat", "chain": "a, b@main"}, headers=H)).json()
        check(store.setting("model.chat") == "a, b@main" and m["overrides"]["chat"], "модели меняются из пульта")
        await c.post("/api/model", json={"role": "chat", "chain": ""}, headers=H)
        check(store.setting("model.chat") is None, "…и возвращаются к .env")
        t = (await c.post("/api/model_test", json={"role": "chat"}, headers=H)).json()
        check(t["ok"], "проверка модели")
        lf = (await c.get("/api/life", headers=H)).json()
        check(lf["sim"] and lf["sim"]["cur"] and "charge" in lf["sim"] and lf["sim"]["weather"],
              f"жизнь в пульте: {lf['sim']['cur']['name']}, заряд {lf['sim']['charge']:.0f}%, {lf['sim']['weather']}")
        lg = (await c.get("/api/log?n=10", headers=H)).json()
        check("lines" in lg, "лог читается")
        r = await c.get("/api/nope", headers=H)
        check(r.status_code == 404, "неизвестный запрос — 404")

        # CSRF и изоляция по instance_id + роль tts
        r = await c.post("/api/fast", json={"on": True})
        check(r.status_code == 403, "локальный POST без X-Pur-Panel/X-Init-Data — 403 (CSRF)")
        r = await c.post("/api/fast", json={"on": True}, headers={"X-Pur-Panel": "1", "Origin": "https://evil.example"})
        check(r.status_code == 403, "локальный POST с чужим Origin — 403")
        r = await c.post("/api/fast", content="{bad", headers={"X-Pur-Panel": "1"})
        check(r.status_code == 400, "битый JSON в POST — 400")
        other_uid = mind.ident.user_for("telegram", "777", "Другой")
        other_iid = mind.ident.instance_for(other_uid)
        other_fid = store.run("INSERT INTO facts(instance_id, about, text, source, ts, kind, importance) VALUES(?,?,?,?,?,?,?)",
                              other_iid, other_uid, "чужой факт", "test", clock.time(), "fact", 3)
        await c.post("/api/fact_delete", json={"id": other_fid}, headers=H)
        check(store.val("SELECT id FROM facts WHERE id=?", other_fid) == other_fid, "чужой факт не удаляется")
        m_tts = (await c.get("/api/models", headers=H)).json()
        check("tts" in m_tts["roles"], "роль tts есть в пульте")

        # ---------- Слой 6: Разум, цели, убеждения, гибридный поиск, embed, Minecraft ----------
        html_page = (await c.get("/")).text
        check('data-tab="mind"' in html_page and "Подумать сейчас" in html_page
              and "Переиндексировать" in html_page and "Эмбеддинги" in html_page
              and "@media (max-width:359px)" in html_page,
              "UI содержит вкладку «Разум», мобильную адаптацию 7 вкладок, гибридный поиск и embed")

        # 1. Грациозная работа без подключённого CognitiveEngine
        orig_cog = getattr(mind, "cognition", None)
        mind.cognition = None
        m_none = (await c.get("/api/mind", headers=H)).json()
        check(m_none["available"] is False and m_none["workspace"] == [] and m_none["goals"] == []
              and all(k in m_none["toggles"] for k in AGI_TOGGLES)
              and all(k in m_none["bounds"] for k in MIND_CONFIG_BOUNDS),
              "GET /api/mind грациозно работает при cognition=None")
        th_none = (await c.post("/api/think_now", json={}, headers=H)).json()
        check(th_none["ok"] is False and "error" in th_none, "POST /api/think_now грациозно отвечает при cognition=None")

        # Подключаем реальный CognitiveEngine и Recall с llm/clock (совместимо до и после mind-wiring)
        mind.cognition = orig_cog if orig_cog is not None else CognitiveEngine(mind)
        if getattr(mind.recall, "llm", None) is None:
            mind.recall.llm = llm
        if getattr(mind.recall, "clock", None) is None:
            mind.recall.clock = clock
        iid = panel.owner_instance()

        # 2. Тумблеры agi.* (валидация + запись в settings)
        r_bad_tog = await c.post("/api/mind_toggle", json={"key": "unknown.toggle", "on": False}, headers=H)
        check(r_bad_tog.status_code == 400 and r_bad_tog.json()["ok"] is False,
              "POST /api/mind_toggle отклоняет неизвестный ключ")
        r_tog = (await c.post("/api/mind_toggle", json={"key": "agi.bg_thoughts", "on": False}, headers=H)).json()
        check(r_tog["ok"] is True and store.setting("agi.bg_thoughts") == "0"
              and r_tog["toggles"]["agi.bg_thoughts"] is False,
              "POST /api/mind_toggle выключает agi.bg_thoughts и сохраняет в settings")
        r_tog2 = (await c.post("/api/mind_toggle", json={"key": "agi.bg_thoughts", "on": True}, headers=H)).json()
        check(r_tog2["ok"] is True and store.setting("agi.bg_thoughts") == "1"
              and r_tog2["toggles"]["agi.bg_thoughts"] is True,
              "POST /api/mind_toggle включает agi.bg_thoughts обратно")

        # 3. Конфиг лимитов с жёстким клампом по MIND_CONFIG_BOUNDS
        r_bad_cfg = await c.post("/api/mind_config", json={"config": {"agi.nope": 10}}, headers=H)
        check(r_bad_cfg.status_code == 400, "POST /api/mind_config отклоняет неизвестный параметр")
        r_cfg_lo = (await c.post("/api/mind_config", json={"config": {
            "agi.thought_min": 1,
            "agi.goal_min": 5,
            "agi.max_thoughts_hour": -10,
            "agi.max_search_day": -2,
            "agi.mc_max_steps": 0,
        }}, headers=H)).json()
        check(r_cfg_lo["ok"] is True
              and r_cfg_lo["config"]["agi.thought_min"] == MIND_CONFIG_BOUNDS["agi.thought_min"][0]
              and r_cfg_lo["config"]["agi.goal_min"] == MIND_CONFIG_BOUNDS["agi.goal_min"][0]
              and r_cfg_lo["config"]["agi.max_thoughts_hour"] == MIND_CONFIG_BOUNDS["agi.max_thoughts_hour"][0]
              and r_cfg_lo["config"]["agi.max_search_day"] == MIND_CONFIG_BOUNDS["agi.max_search_day"][0]
              and r_cfg_lo["config"]["agi.mc_max_steps"] == MIND_CONFIG_BOUNDS["agi.mc_max_steps"][0]
              and store.setting("agi.thought_min") == str(MIND_CONFIG_BOUNDS["agi.thought_min"][0]),
              "POST /api/mind_config жёстко клампит заниженные значения по нижней границе")
        r_cfg_hi = (await c.post("/api/mind_config", json={"config": {
            "agi.thought_min": 9999,
            "agi.goal_min": 99999,
            "agi.max_thoughts_hour": 500,
            "agi.max_search_day": 100,
            "agi.mc_max_steps": 99,
        }}, headers=H)).json()
        check(r_cfg_hi["ok"] is True
              and r_cfg_hi["config"]["agi.thought_min"] == MIND_CONFIG_BOUNDS["agi.thought_min"][1]
              and r_cfg_hi["config"]["agi.goal_min"] == MIND_CONFIG_BOUNDS["agi.goal_min"][1]
              and r_cfg_hi["config"]["agi.max_thoughts_hour"] == MIND_CONFIG_BOUNDS["agi.max_thoughts_hour"][1]
              and r_cfg_hi["config"]["agi.max_search_day"] == MIND_CONFIG_BOUNDS["agi.max_search_day"][1]
              and r_cfg_hi["config"]["agi.mc_max_steps"] == MIND_CONFIG_BOUNDS["agi.mc_max_steps"][1]
              and store.setting("agi.mc_max_steps") == str(MIND_CONFIG_BOUNDS["agi.mc_max_steps"][1]),
              "POST /api/mind_config жёстко клампит завышенные значения по верхней границе")
        # Вернём рабочие значения
        await c.post("/api/mind_config", json={"config": {"agi.thought_min": 30, "agi.max_thoughts_hour": 3}}, headers=H)

        # 4. POST /api/think_now + GET /api/mind + GET /api/state (mind summary)
        th = (await c.post("/api/think_now", json={}, headers=H)).json()
        check(th["ok"] is True and th["thought"] and "осциллограф" in th["thought"]["text"]
              and len(th["workspace"]) >= 1,
              "POST /api/think_now генерирует мысль и обновляет Global Workspace")

        # 5. Цели: add / set / FK-safe delete (с дочерней целью)
        r_gbad = await c.post("/api/goal_add", json={"title": "   "}, headers=H)
        check(r_gbad.status_code == 400, "POST /api/goal_add отклоняет пустое название")
        gp = (await c.post("/api/goal_add", json={
            "title": "Починить старый приёмник", "domain": "project", "why": "ловит короткие волны", "priority": 3
        }, headers=H)).json()
        gp_id = gp["id"]
        gc = (await c.post("/api/goal_add", json={
            "title": "Найти конденсатор для приёмника", "domain": "project", "priority": 2, "parent_id": gp_id
        }, headers=H)).json()
        gc_id = gc["id"]
        check(gp["ok"] and gp_id and gc["ok"] and gc["goal"]["parent_id"] == gp_id,
              "POST /api/goal_add создаёт родительскую и дочернюю цели")

        gupd = (await c.post("/api/goal_set", json={"id": gc_id, "status": "paused", "progress": 0.45, "priority": 5}, headers=H)).json()
        check(gupd["ok"] and gupd["goal"]["status"] == "paused"
              and abs(gupd["goal"]["progress"] - 0.45) < 1e-6 and gupd["goal"]["priority"] == 5,
              "POST /api/goal_set обновляет status/progress/priority")
        await c.post("/api/goal_set", json={"id": gc_id, "status": "active"}, headers=H)

        gdel = (await c.post("/api/goal_delete", json={"id": gp_id}, headers=H)).json()
        child_row = store.one("SELECT id, parent_id FROM goals WHERE id=?", gc_id)
        check(gdel["ok"] and store.val("SELECT id FROM goals WHERE id=?", gp_id) is None
              and child_row is not None and child_row["parent_id"] is None,
              "POST /api/goal_delete удаляет родительскую цель FK-безопасно (parent_id у дочерней → NULL)")

        # 6. Убеждения: add / set (кламп 0.05..0.98) / FK-safe delete (с prediction_errors.lesson_id)
        badd = (await c.post("/api/belief_add", json={
            "domain": "chess", "rule": "Проверять вилки конём перед разменом ферзей", "confidence": 0.7
        }, headers=H)).json()
        bid = badd["id"]
        check(badd["ok"] and bid and abs(badd["belief"]["confidence"] - 0.7) < 1e-6,
              "POST /api/belief_add сохраняет убеждение")
        bhi = (await c.post("/api/belief_set", json={"id": bid, "confidence": 5.0}, headers=H)).json()
        blo = (await c.post("/api/belief_set", json={"id": bid, "confidence": -2.0}, headers=H)).json()
        bst = (await c.post("/api/belief_set", json={"id": bid, "delta": 0.25, "status": "archived"}, headers=H)).json()
        check(bhi["ok"] and abs(bhi["belief"]["confidence"] - 0.98) < 1e-6
              and blo["ok"] and abs(blo["belief"]["confidence"] - 0.05) < 1e-6
              and bst["ok"] and abs(bst["belief"]["confidence"] - 0.30) < 1e-6
              and bst["belief"]["status"] == "archived",
              "POST /api/belief_set клампит уверенность 0.05..0.98 и обновляет статус")
        await c.post("/api/belief_set", json={"id": bid, "status": "active", "confidence": 0.75}, headers=H)

        # Создаём ссылку prediction_errors.lesson_id -> bid и проверяем FK-безопасное удаление
        pe_id = store.run(
            "INSERT INTO prediction_errors(instance_id, domain, expected, actual, surprise, lesson_id, resolved, ts) "
            "VALUES(?,?,?,?,?,?,0,?)",
            iid, "chess", "ожидала спокойный эндшпиль", "зевнула вилку конём", 0.8, bid, clock.time(),
        )
        # Сначала проверим GET /api/mind целиком (пока belief и prediction_error оба на месте)
        mind_snap = (await c.get("/api/mind", headers=H)).json()
        check(mind_snap["available"] is True and len(mind_snap["workspace"]) >= 1
              and len(mind_snap["goals"]) >= 1 and len(mind_snap["thoughts"]) >= 1
              and len(mind_snap["beliefs"]) >= 1 and len(mind_snap["prediction_errors"]) >= 1
              and "llm_today" in mind_snap["counters"],
              "GET /api/mind возвращает полную сводку (workspace, goals, thoughts, beliefs, errors, counters)")

        st_now = (await c.get("/api/state", headers=H)).json()
        check(st_now["mind"]["active_goals"] >= 1 and "осциллограф" in st_now["mind"]["last_thought"]
              and st_now["mind"]["recall_mode"] in ("hybrid_local", "hybrid_api", "fts_only"),
              "GET /api/state включает компактную сводку mind")

        # 7. GET /api/memory: diary kind ('day' и 'episode')
        store.run("INSERT INTO diary(instance_id, day, text, kind, ts) VALUES(?,?,?,?,?)",
                  iid, "2026-11-07", "Запись дня", "day", clock.time())
        store.run("INSERT INTO diary(instance_id, day, text, kind, ts) VALUES(?,?,?,?,?)",
                  iid, "2026-11-07", "Эпизодический итог дня", "episode", clock.time())
        mem2 = (await c.get("/api/memory", headers=H)).json()
        diary_kinds = {d.get("kind") for d in mem2["diary"]}
        check("day" in diary_kinds and "episode" in diary_kinds and mem2.get("recall") is not None,
              "GET /api/memory возвращает kind='episode' в дневнике и диагностику recall")

        # 8. Гибридный GET /api/recall + POST /api/recall_reindex
        reidx = (await c.post("/api/recall_reindex", json={"limit": 100}, headers=H)).json()
        check(reidx["ok"] is True and reidx["diagnostics"] is not None
              and reidx["diagnostics"]["vec_indexed"] > 0
              and reidx["diagnostics"]["vec_total"] >= reidx["diagnostics"]["vec_indexed"],
              f"POST /api/recall_reindex доиндексирует память ({reidx['diagnostics']['vec_indexed']}/{reidx['diagnostics']['vec_total']})")

        rec_res = (await c.get("/api/recall?q=вилки+конём+осциллограф", headers=H)).json()
        check(all(k in rec_res for k in ("facts", "messages", "events", "beliefs", "thoughts", "diagnostics"))
              and len(rec_res["beliefs"]) >= 1 and len(rec_res["thoughts"]) >= 1
              and rec_res["beliefs"][0]["via"] in ("fts", "vec", "fts+vec")
              and "score" in rec_res["beliefs"][0] and "fts_score" in rec_res["beliefs"][0]
              and "vec_score" in rec_res["beliefs"][0]
              and rec_res["diagnostics"]["mode"] == "hybrid_local",
              "GET /api/recall возвращает beliefs, thoughts, diagnostics и скоры fts/vec/via")

        # Теперь удаляем убеждение, на которое ссылается prediction_errors.lesson_id -> FK-safe!
        bdel = (await c.post("/api/belief_delete", json={"id": bid}, headers=H)).json()
        pe_row = store.one("SELECT id, lesson_id FROM prediction_errors WHERE id=?", pe_id)
        check(bdel["ok"] is True and store.val("SELECT id FROM beliefs WHERE id=?", bid) is None
              and pe_row is not None and pe_row["lesson_id"] is None,
              "POST /api/belief_delete удаляет убеждение FK-безопасно (prediction_errors.lesson_id → NULL)")

        # 9. Роль embed в GET /api/models и POST /api/model_test (пустая цепочка и настроенный мок)
        check("embed" in m_tts["roles"] and m_tts["roles"]["embed"] == [],
              "роль embed присутствует в GET /api/models (по умолчанию пустая цепочка)")
        te_empty = (await c.post("/api/model_test", json={"role": "embed"}, headers=H)).json()
        check(te_empty["ok"] is True and "фоллбек" in (te_empty.get("note") or "").lower(),
              "POST /api/model_test(role='embed') при пустой цепочке возвращает ok + локальный фоллбек")

        await c.post("/api/model", json={"role": "embed", "chain": "bge-m3@main"}, headers=H)
        te_api = (await c.post("/api/model_test", json={"role": "embed"}, headers=H)).json()
        check(te_api["ok"] is True and te_api.get("dim") == 8 and te_api.get("model") == "bge-m3"
              and llm.embed_calls and llm.embed_calls[-1] == ["проверка"],
              "POST /api/model_test(role='embed') с моделью вызывает llm.embed(['проверка']) и возвращает dim")
        # Проверяем гибридный GET /api/recall и reindex в API-режиме (hybrid_api)
        reidx_api = (await c.post("/api/recall_reindex", json={"limit": 100}, headers=H)).json()
        rec_api = (await c.get("/api/recall?q=осциллограф", headers=H)).json()
        check(reidx_api["ok"] is True and rec_api["diagnostics"]["mode"] == "hybrid_api"
              and rec_api["diagnostics"]["embed_model"] == "bge-m3",
              "GET /api/recall в API-режиме использует embed_query и возвращает mode=hybrid_api")
        await c.post("/api/model", json={"role": "embed", "chain": ""}, headers=H)

        # 10. Minecraft в GET /api/life и POST /api/mc_action
        lf_nomc = (await c.get("/api/life", headers=H)).json()
        check(lf_nomc.get("minecraft") is None, "GET /api/life возвращает minecraft=None без платформы")

        fake_mc = FakeMinecraft()
        mind.platforms["minecraft"] = fake_mc
        lf_mc = (await c.get("/api/life", headers=H)).json()
        check(lf_mc["minecraft"] is not None and lf_mc["minecraft"]["in_world"] is True
              and lf_mc["minecraft"]["world"] == "TestLAN",
              "GET /api/life возвращает статус minecraft из status_dict()")

        mc_sk = (await c.post("/api/mc_action", json={"action": "skill", "skill": "scan_area", "params": {"radius": 12}}, headers=H)).json()
        check(mc_sk["ok"] is True and fake_mc.skills and fake_mc.skills[-1][0] == "scan_area",
              "POST /api/mc_action(skill) безопасно вызывает send_skill")
        mc_bad = await c.post("/api/mc_action", json={"action": "skill", "skill": "drop_table_evil"}, headers=H)
        check(mc_bad.status_code == 400, "POST /api/mc_action отклоняет неизвестный навык")

        mc_goal_empty = await c.post("/api/mc_action", json={"action": "goal", "goal": "  "}, headers=H)
        check(mc_goal_empty.status_code == 400, "POST /api/mc_action(goal) отклоняет пустую цель")
        if mind.cognition.mc_planner is not None:
            started_goals = []
            orig_run_goal = mind.cognition.mc_planner.run_goal
            async def _spy_run_goal(cid_arg, iid_arg, g_text):
                started_goals.append((cid_arg, iid_arg, g_text))
                return {"ok": True, "status": "done", "steps": 0, "summary": "ok", "history": []}
            mind.cognition.mc_planner.run_goal = _spy_run_goal
            mc_g = (await c.post("/api/mc_action", json={"action": "goal", "goal": "добыть дрова"}, headers=H)).json()
            await settle(mind, clock, seconds=0)
            mind.cognition.mc_planner.run_goal = orig_run_goal
            check(mc_g["ok"] is True and mc_g.get("started") is True
                  and started_goals and started_goals[-1][2] == "добыть дрова",
                  "POST /api/mc_action(goal) запускает ограниченный mc_planner.run_goal")

        aborted_reasons = []
        if mind.cognition.mc_planner is not None:
            orig_abort = mind.cognition.mc_planner.abort
            def _spy_abort(reason="owner_stop"):
                aborted_reasons.append(reason)
                return orig_abort(reason)
            mind.cognition.mc_planner.abort = _spy_abort
        mc_stop = (await c.post("/api/mc_action", json={"action": "stop"}, headers=H)).json()
        check(mc_stop["ok"] is True and fake_mc.cancelled >= 1
              and any(a.get("cmd") == "stop" for a in fake_mc.actions)
              and (mind.cognition.mc_planner is None or "panel_stop" in aborted_reasons),
              "POST /api/mc_action(stop) отменяет навык, прерывает mc_planner и шлёт stop")

        # 11. CSRF защита на всех новых POST-эндпоинтах
        csrf_eps = [
            ("/api/mind_toggle", {"key": "agi.goals", "on": False}),
            ("/api/mind_config", {"config": {"agi.thought_min": 20}}),
            ("/api/think_now", {}),
            ("/api/goal_add", {"title": "csrf goal"}),
            ("/api/goal_set", {"id": gc_id, "status": "done"}),
            ("/api/goal_delete", {"id": gc_id}),
            ("/api/belief_set", {"id": 1, "confidence": 0.5}),
            ("/api/belief_delete", {"id": 1}),
            ("/api/recall_reindex", {}),
            ("/api/mc_action", {"action": "stop"}),
        ]
        csrf_statuses = [(await c.post(ep, json=payload)).status_code for ep, payload in csrf_eps]
        check(all(st == 403 for st in csrf_statuses),
              f"CSRF отклоняет все {len(csrf_eps)} новых POST-эндпоинтов без заголовка (403)")

        # 12. Изоляция instance_id для целей и убеждений
        other_gid = mind.cognition.goals.add(other_iid, "Чужая цель другого пользователя", domain="life", priority=3)
        other_bid = mind.cognition.beliefs.add_or_reinforce(other_iid, "social", "Чужое убеждение", confidence=0.7)
        r_og_set = await c.post("/api/goal_set", json={"id": other_gid, "status": "done", "progress": 1.0}, headers=H)
        r_og_del = await c.post("/api/goal_delete", json={"id": other_gid}, headers=H)
        r_ob_set = await c.post("/api/belief_set", json={"id": other_bid, "confidence": 0.1}, headers=H)
        r_ob_del = await c.post("/api/belief_delete", json={"id": other_bid}, headers=H)
        other_g_row = store.one("SELECT status, progress FROM goals WHERE id=?", other_gid)
        other_b_row = store.one("SELECT confidence, status FROM beliefs WHERE id=?", other_bid)
        check(r_og_set.status_code == 404 and r_og_del.status_code == 404
              and other_g_row is not None and other_g_row["status"] == "active"
              and r_ob_set.status_code == 404 and r_ob_del.status_code == 404
              and other_b_row is not None and abs(other_b_row["confidence"] - 0.7) < 1e-6,
              "изоляция instance_id: чужие цели и убеждения нельзя изменить или удалить")

        # ---------- Слой 7: Обучение SM-2, Навыки, Theory of Mind, Гипотезы ----------
        check("Обучение SM-2" in html_page and "Навыки-рецепты" in html_page
              and "Модель людей (ToM)" in html_page and "Гипотезы/аналогии" in html_page
              and "Учиться сейчас" in html_page and "Навыки и Люди" in html_page
              and "Интервал учёбы (мин)" in html_page and "Учёба/день" in html_page
              and 'seg-wrap' in html_page,
              "UI содержит 6 подвкладок «Разум», тумблеры и поля для Learning/Skills/ToM/Reasoning")

        # 13. GET /api/mind при cognition=None тоже возвращает concepts/learning_stats/skills/mental_models/hypotheses
        check(all(k in m_none for k in ("concepts", "learning_stats", "skills", "mental_models", "hypotheses"))
              and isinstance(m_none["learning_stats"], dict)
              and "total" in m_none["learning_stats"],
              "GET /api/mind при cognition=None заполняет concepts, learning_stats, skills, mental_models, hypotheses")

        # 14. Новые тумблеры agi.learning / agi.skills / agi.tom / agi.reasoning
        new_toggles = ("agi.learning", "agi.skills", "agi.tom", "agi.reasoning")
        tog_ok = True
        for tk in new_toggles:
            r_off = (await c.post("/api/mind_toggle", json={"key": tk, "on": False}, headers=H)).json()
            r_on = (await c.post("/api/mind_toggle", json={"key": tk, "on": True}, headers=H)).json()
            if not (r_off["ok"] and r_off["toggles"][tk] is False and r_on["ok"] and r_on["toggles"][tk] is True):
                tog_ok = False
        check(tog_ok, "POST /api/mind_toggle поддерживает agi.learning, agi.skills, agi.tom, agi.reasoning")

        # 15. Клампинг agi.study_min [15, 720] и agi.max_study_day [0, 12]
        r_st_lo = (await c.post("/api/mind_config", json={"config": {
            "agi.study_min": 1, "agi.max_study_day": -5,
        }}, headers=H)).json()
        r_st_hi = (await c.post("/api/mind_config", json={"config": {
            "agi.study_min": 9999, "agi.max_study_day": 99,
        }}, headers=H)).json()
        check(r_st_lo["ok"] and r_st_lo["config"]["agi.study_min"] == 15 and r_st_lo["config"]["agi.max_study_day"] == 0
              and r_st_hi["ok"] and r_st_hi["config"]["agi.study_min"] == 720 and r_st_hi["config"]["agi.max_study_day"] == 12
              and store.setting("agi.study_min") == "720" and store.setting("agi.max_study_day") == "12",
              "POST /api/mind_config жёстко клампит agi.study_min [15,720] и agi.max_study_day [0,12]")
        await c.post("/api/mind_config", json={"config": {"agi.study_min": 120, "agi.max_study_day": 3}}, headers=H)

        # 16. POST /api/study_now (явная тема + грациозный фоллбек без LLM)
        st_res = (await c.post("/api/study_now", json={"topic": "Эффект Доплера"}, headers=H)).json()
        check(st_res["ok"] is True and st_res["result"]
              and st_res["result"]["name"] == "Эффект Доплера"
              and st_res["result"]["concept_id"] > 0
              and st_res["result"]["hypothesis_id"] is not None,
              "POST /api/study_now запускает учебную сессию, создаёт понятие, гипотезу и мысль study")

        orig_llm = mind.llm
        mind.llm = None
        st_nollm = (await c.post("/api/study_now", json={"topic": "Квантовая механика"}, headers=H)).json()
        mind.llm = orig_llm
        check(st_nollm["ok"] is False and st_nollm.get("result") is None and "error" in st_nollm,
              "POST /api/study_now грациозно отвечает при отсутствии LLM")

        # 17. POST /api/concept_add + связи + POST /api/concept_delete (FK-безопасно с concept_links и hypotheses)
        c_bad = await c.post("/api/concept_add", json={"name": "   "}, headers=H)
        check(c_bad.status_code == 400, "POST /api/concept_add отклоняет пустое название")
        c_add = (await c.post("/api/concept_add", json={
            "name": "Резонанс",
            "domain": "science",
            "summary": "Резкий рост амплитуды колебаний при совпадении частот",
            "gap": "как влияет добротность колебательного контура",
        }, headers=H)).json()
        cid_res = c_add["id"]
        check(c_add["ok"] is True and cid_res > 0
              and c_add["concept"]["domain"] == "science"
              and "как влияет добротность колебательного контура" in c_add["concept"]["gaps"]
              and c_add["concept"]["effective_mastery"] > 0,
              "POST /api/concept_add создаёт понятие с domain, summary, gap и effective_mastery")

        # Создаём связь concept_links и гипотезу с concept_id -> cid_res
        learn_eng = LearningEngine(store, clock)
        doppler_id = st_res["result"]["concept_id"]
        link_id = learn_eng.link_concepts(iid, cid_res, doppler_id, relation="analogous", note="волновые явления")
        reas_eng = ReasoningEngine(store, clock, beliefs=mind.cognition.beliefs, metacog=mind.cognition.metacog)
        hyp_linked_id = reas_eng.propose(
            iid, "science", "Увеличение добротности сужает полосу резонанса",
            prediction="пик амплитуды станет острее", confidence=0.72, concept_id=cid_res,
        )
        hyp_refute_id = reas_eng.propose(
            iid, "science", "Частота звука не зависит от движения источника",
            prediction="тон сирены не изменится при проезде", confidence=0.30,
        )

        # Заполняем SkillLibrary (v1 -> superseded, v2 -> active с parent_skill_id=v1) и TheoryOfMind
        sk_eng = SkillLibrary(store, clock)
        sk_v1 = sk_eng.register(
            iid, "mc", "Добыть дерево", "нарубить дуб для верстака",
            [{"skill": "gather_block", "params": {"block": "oak_log", "count": 4}}],
            success=True,
        )
        sk_v2 = sk_eng.record_outcome(
            iid, sk_v1, ok=False,
            improved_steps=[
                {"skill": "scan_area", "params": {"radius": 16}},
                {"skill": "gather_block", "params": {"block": "oak_log", "count": 6}},
            ],
        )
        tom_eng = TheoryOfMind(store, clock)
        owner_uid = mind.ident.owner_id()
        tom_eng.observe_user_messages(iid, owner_uid, ["Ура, всё получилось!! Класс!"])
        tom_eng.update_from_reflection(iid, owner_uid, {
            "current_needs": "поделиться радостью от запуска",
            "shared_context": ["проект осциллограф"],
            "style_note": "пишет энергично и коротко",
        })

        # 18. GET /api/mind возвращает все 5 новых ключей с живыми данными
        mind_full = (await c.get("/api/mind", headers=H)).json()
        check(len(mind_full["concepts"]) >= 2
              and mind_full["learning_stats"]["total"] >= 2
              and mind_full["learning_stats"]["links"] >= 1
              and len(mind_full["skills"]) >= 2
              and len(mind_full["mental_models"]) >= 1
              and mind_full["mental_models"][0]["inferred_mood"] == "excited"
              and bool(mind_full["mental_models"][0]["name"])
              and len(mind_full["hypotheses"]) >= 2
              and any(th["kind"] == "study" for th in mind_full["thoughts"]),
              "GET /api/mind возвращает concepts, learning_stats, skills, mental_models, hypotheses и study-мысли")

        # 19. POST /api/hypothesis_eval: подтверждение -> promotion в beliefs, опровержение -> prediction_error
        he_bad = await c.post("/api/hypothesis_eval", json={"id": hyp_linked_id}, headers=H)
        check(he_bad.status_code == 400, "POST /api/hypothesis_eval отклоняет запрос без confirmed")
        he_ok = (await c.post("/api/hypothesis_eval", json={
            "id": hyp_linked_id, "confirmed": True, "note": "проверено на контуре",
        }, headers=H)).json()
        promoted_bid = he_ok.get("promoted_belief_id")
        promoted_row = store.one("SELECT id, rule, status FROM beliefs WHERE id=? AND instance_id=?", promoted_bid, iid) if promoted_bid else None
        check(he_ok["ok"] is True and he_ok["hypothesis"]["status"] == "confirmed"
              and he_ok["hypothesis"]["evidence_for"] == 1
              and promoted_bid is not None and promoted_row is not None
              and "добротности" in promoted_row["rule"],
              "POST /api/hypothesis_eval(confirmed=True) подтверждает гипотезу и повышает её до убеждения в beliefs")

        he_no = (await c.post("/api/hypothesis_eval", json={
            "id": hyp_refute_id, "confirmed": False, "note": "тон изменился на практике",
        }, headers=H)).json()
        pe_ref_id = he_no.get("prediction_error_id")
        check(he_no["ok"] is True and he_no["hypothesis"]["status"] == "refuted"
              and he_no["hypothesis"]["evidence_against"] == 1
              and pe_ref_id is not None
              and store.val("SELECT id FROM prediction_errors WHERE id=?", pe_ref_id) == pe_ref_id,
              "POST /api/hypothesis_eval(confirmed=False) опровергает гипотезу и фиксирует prediction_error")

        # 20. FK-безопасное удаление concept (с concept_links и hypotheses.concept_id)
        cdel = (await c.post("/api/concept_delete", json={"id": cid_res}, headers=H)).json()
        hyp_after_cdel = store.one("SELECT id, concept_id FROM hypotheses WHERE id=?", hyp_linked_id)
        check(cdel["ok"] is True and store.val("SELECT id FROM concepts WHERE id=?", cid_res) is None
              and store.val("SELECT id FROM concept_links WHERE id=?", link_id) is None
              and hyp_after_cdel is not None and hyp_after_cdel["concept_id"] is None,
              "POST /api/concept_delete FK-безопасно удаляет понятие, его связи и обнуляет hypotheses.concept_id")

        # 21. FK-безопасное удаление skill (родительский v1, на который ссылается v2.parent_skill_id)
        skdel = (await c.post("/api/skill_delete", json={"id": sk_v1}, headers=H)).json()
        sk_v2_row = store.one("SELECT id, parent_skill_id FROM skills WHERE id=?", sk_v2)
        check(skdel["ok"] is True and store.val("SELECT id FROM skills WHERE id=?", sk_v1) is None
              and sk_v2_row is not None and sk_v2_row["parent_skill_id"] is None,
              "POST /api/skill_delete FK-безопасно удаляет родительский навык (parent_skill_id у потомка → NULL)")

        # 22. POST /api/hypothesis_delete
        hdel = (await c.post("/api/hypothesis_delete", json={"id": hyp_refute_id}, headers=H)).json()
        check(hdel["ok"] is True and store.val("SELECT id FROM hypotheses WHERE id=?", hyp_refute_id) is None,
              "POST /api/hypothesis_delete удаляет гипотезу")

        # 23. CSRF защита на всех 6 новых POST-эндпоинтах
        csrf_new_eps = [
            ("/api/study_now", {"topic": "csrf"}),
            ("/api/concept_add", {"name": "csrf concept"}),
            ("/api/concept_delete", {"id": doppler_id}),
            ("/api/skill_delete", {"id": sk_v2}),
            ("/api/hypothesis_eval", {"id": hyp_linked_id, "confirmed": True}),
            ("/api/hypothesis_delete", {"id": hyp_linked_id}),
        ]
        csrf_new_st = [(await c.post(ep, json=payload)).status_code for ep, payload in csrf_new_eps]
        check(all(st == 403 for st in csrf_new_st),
              f"CSRF отклоняет все {len(csrf_new_eps)} новых эндпоинтов обучения/навыков/гипотез без заголовка (403)")

        # 24. Кросс-инстанс изоляция для concepts, skills и hypotheses
        other_cid = learn_eng.learn_concept(other_iid, "Чужое понятие", summary="секрет", domain="general")
        other_sid = sk_eng.register(other_iid, "mc", "Чужой навык", "триггер", ["шаг 1"])
        other_hid = reas_eng.propose(other_iid, "general", "Чужая гипотеза другого инстанса", confidence=0.6)
        r_oc_del = await c.post("/api/concept_delete", json={"id": other_cid}, headers=H)
        r_os_del = await c.post("/api/skill_delete", json={"id": other_sid}, headers=H)
        r_oh_eval = await c.post("/api/hypothesis_eval", json={"id": other_hid, "confirmed": True}, headers=H)
        r_oh_del = await c.post("/api/hypothesis_delete", json={"id": other_hid}, headers=H)
        other_h_row = store.one("SELECT status, evidence_for FROM hypotheses WHERE id=?", other_hid)
        check(r_oc_del.status_code == 404 and store.val("SELECT id FROM concepts WHERE id=?", other_cid) == other_cid
              and r_os_del.status_code == 404 and store.val("SELECT id FROM skills WHERE id=?", other_sid) == other_sid
              and r_oh_eval.status_code == 404 and r_oh_del.status_code == 404
              and other_h_row is not None and other_h_row["status"] == "open" and other_h_row["evidence_for"] == 0,
              "изоляция instance_id: чужие понятия, навыки и гипотезы нельзя оценить или удалить")

        # 25. POST /api/model нормализует цепочку и сбрасывает кэши no_json_mode / no_embed / no_embed_dim
        mind.llm.no_json_mode = {("main", "old-model")}
        mind.llm.no_embed = {("main", "old-emb")}
        mind.llm.no_embed_dim = {("main", "old-emb")}
        m_set = (await c.post("/api/model", json={
            "role": "smart",
            "chain": "  gpt-6-sol \n , , deepseek-v4-pro  ",
        }, headers=H)).json()
        check(store.setting("model.smart") == "gpt-6-sol, deepseek-v4-pro"
              and [x["model"] for x in m_set["roles"]["smart"]] == ["gpt-6-sol", "deepseek-v4-pro"]
              and len(mind.llm.no_json_mode) == 0
              and len(mind.llm.no_embed) == 0
              and len(mind.llm.no_embed_dim) == 0,
              "POST /api/model нормализует цепочку и очищает no_json_mode/no_embed/no_embed_dim")

        # 26. GET /api/model_list: успех и грациозная ошибка + UI элементы списка моделей
        async def fake_list_models(provider="main"):
            return ["deepseek-v4-flash", "gpt-6-sol"] if provider == "main" else ["bge-m3"]
        mind.llm.list_models = fake_list_models
        ml_ok = (await c.get("/api/model_list?provider=main", headers=H)).json()
        check(ml_ok == {"provider": "main", "models": ["deepseek-v4-flash", "gpt-6-sol"], "count": 2},
              "GET /api/model_list возвращает provider, models и count")

        async def fail_list_models(provider="main"):
            raise RuntimeError("HTTP 502: bad gateway")
        mind.llm.list_models = fail_list_models
        ml_err = (await c.get("/api/model_list?provider=main", headers=H)).json()
        check(ml_err["provider"] == "main" and ml_err["models"] == [] and ml_err["count"] == 0
              and "502" in ml_err.get("error", ""),
              "GET /api/model_list грациозно возвращает error при сбое провайдера")

        check("Запросить список" in html_page and "Список моделей у провайдера" in html_page
              and 'id="models-dl"' in html_page and "data-mset=" in html_page,
              "UI содержит карточку запроса списка моделей и datalist автодополнения")

        # 27. Gateway.list_models() поддерживает форматы data / models / list
        from pur.llm import Gateway, Provider

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.text = ""
            def json(self):
                return self._payload

        class _FakeClient:
            def __init__(self, payloads):
                self._payloads = list(payloads)
            async def get(self, url, headers=None, timeout=None):
                return _FakeResp(200, self._payloads.pop(0))
            async def aclose(self):
                pass

        gw = Gateway(store, clock, providers={"main": Provider("main", "https://example.test/v1", "k")})
        gw.client = _FakeClient([
            {"data": [{"id": "b"}, {"id": "a"}, {"id": "b"}, {"id": ""}]},
            {"models": [{"name": "m2"}, "m1"]},
            ["z-model", {"id": "a-model"}],
        ])
        r_data = await gw.list_models("main")
        r_mods = await gw.list_models("main")
        r_list = await gw.list_models("main")
        await gw.close()
        check(r_data == ["a", "b"] and r_mods == ["m1", "m2"] and r_list == ["a-model", "z-model"],
              "Gateway.list_models() корректно парсит data, models и списки строк/объектов")

        # ---------- Слой 8 (Wave 3): Граф знаний, графики диагностики и все расширенные навыки ----------
        # 28. UI-элементы для всех 8 новых тумблеров, 2 конфигов, 2 подвкладок, SVG графа и инструментов
        ui_tokens = (
            "Симулятор “что если”",
            "Эмоциональная память",
            "Главы жизни и интересы",
            "Критическая проверка",
            "Творческие проекты",
            "Песочница расчётов",
            "Соц. граф групп",
            "Авто-бюджет при сбоях",
            "agi.creative_min",
            "agi.max_creative_day",
            "Граф и Графики",
            "Проекты и Инструменты",
            'viewBox="0 0 640 380"',
            "Запустить диагностику",
            "Собрать главу",
            "Шаг проекта",
            "Проверить поиском",
            "Посчитать",
        )
        check(all(tok in html_page for tok in ui_tokens),
              "UI содержит 8 новых тумблеров, creative-конфиг, 2 новые подвкладки, SVG-граф и студию инструментов")

        # 29. GET /api/mind при cognition=None тоже содержит все 8 новых расширенных ключей
        adv_keys = (
            "affective_tags", "chapters", "interests", "epistemic_claims",
            "creative_projects", "social_graph", "diagnostics", "budget_scale",
        )
        check(all(k in m_none for k in adv_keys)
              and isinstance(m_none["social_graph"], dict)
              and "edges" in m_none["social_graph"] and "profiles" in m_none["social_graph"]
              and isinstance(m_none["diagnostics"], dict)
              and "latest" in m_none["diagnostics"] and "timeline" in m_none["diagnostics"]
              and isinstance(m_none["budget_scale"], (int, float)),
              "GET /api/mind при cognition=None всегда возвращает все 8 расширенных ключей")

        # 30. Все 8 новых тумблеров через POST /api/mind_toggle
        adv_toggles = (
            "agi.counterfactual", "agi.affect", "agi.narrative", "agi.epistemic",
            "agi.creative", "agi.sandbox", "agi.social_graph", "agi.auto_budget",
        )
        adv_tog_ok = True
        for tk in adv_toggles:
            r_off = (await c.post("/api/mind_toggle", json={"key": tk, "on": False}, headers=H)).json()
            r_on = (await c.post("/api/mind_toggle", json={"key": tk, "on": True}, headers=H)).json()
            if not (r_off["ok"] and r_off["toggles"][tk] is False and r_on["ok"] and r_on["toggles"][tk] is True):
                adv_tog_ok = False
        check(adv_tog_ok, "POST /api/mind_toggle переключает все 8 новых тумблеров Wave 3")

        # 31. Клампинг agi.creative_min [30, 1440] и agi.max_creative_day [0, 6]
        r_cr_lo = (await c.post("/api/mind_config", json={"config": {
            "agi.creative_min": 5, "agi.max_creative_day": -3,
        }}, headers=H)).json()
        r_cr_hi = (await c.post("/api/mind_config", json={"config": {
            "agi.creative_min": 9999, "agi.max_creative_day": 50,
        }}, headers=H)).json()
        check(r_cr_lo["ok"] and r_cr_lo["config"]["agi.creative_min"] == 30 and r_cr_lo["config"]["agi.max_creative_day"] == 0
              and r_cr_hi["ok"] and r_cr_hi["config"]["agi.creative_min"] == 1440 and r_cr_hi["config"]["agi.max_creative_day"] == 6
              and store.setting("agi.creative_min") == "1440" and store.setting("agi.max_creative_day") == "6",
              "POST /api/mind_config жёстко клампит agi.creative_min [30,1440] и agi.max_creative_day [0,6]")
        await c.post("/api/mind_config", json={"config": {"agi.creative_min": 180, "agi.max_creative_day": 2}}, headers=H)

        # 32. POST /api/calc: математика, print, блокировка import os / dunder, пустой код, выключенный тумблер
        calc_math = (await c.post("/api/calc", json={"code": "sum(x**2 for x in range(1, 11))"}, headers=H)).json()
        calc_print = (await c.post("/api/calc", json={"code": "x = round(math.sqrt(2), 4)\nprint('ans:', x)"}, headers=H)).json()
        calc_esc1 = (await c.post("/api/calc", json={"code": "import os\nos.listdir('.')"}, headers=H)).json()
        calc_esc2 = (await c.post("/api/calc", json={"code": "().__class__.__bases__"}, headers=H)).json()
        calc_empty = await c.post("/api/calc", json={"code": "   "}, headers=H)
        check(calc_math["ok"] is True and calc_math["result"] == "385" and calc_math["steps"] > 0
              and calc_print["ok"] is True and "1.4142" in calc_print["output"]
              and calc_esc1["ok"] is False and bool(calc_esc1["error"])
              and calc_esc2["ok"] is False and bool(calc_esc2["error"])
              and calc_empty.status_code == 400,
              "POST /api/calc считает математику/print, блокирует import os и dunder-escape, отклоняет пустой код")

        await c.post("/api/mind_toggle", json={"key": "agi.sandbox", "on": False}, headers=H)
        calc_off = (await c.post("/api/calc", json={"code": "2 + 2"}, headers=H)).json()
        await c.post("/api/mind_toggle", json={"key": "agi.sandbox", "on": True}, headers=H)
        check(calc_off["ok"] is False and "выключ" in calc_off["error"].lower() and calc_off["steps"] == 0,
              "POST /api/calc уважает выключенный тумблер agi.sandbox")

        # 33. POST /api/chapter_now
        ch_res = (await c.post("/api/chapter_now", json={}, headers=H)).json()
        check(ch_res["ok"] is True and ch_res["chapter"]
              and "осциллограф" in ch_res["chapter"]["title"].lower()
              and len(ch_res["chapter"]["themes"]) >= 2
              and store.val("SELECT COUNT(*) FROM life_chapters WHERE instance_id=?", iid) >= 1,
              "POST /api/chapter_now сводит главу жизни через NarrativeIdentity и сохраняет в БД")

        # 34. POST /api/creative_step (create + step + auto) и POST /api/creative_delete
        cr_new = (await c.post("/api/creative_step", json={"title": "Мини-атлас волн", "kind": "note"}, headers=H)).json()
        cr_pid = cr_new.get("id")
        cr_adv = (await c.post("/api/creative_step", json={"id": cr_pid}, headers=H)).json()
        cr_auto = (await c.post("/api/creative_step", json={}, headers=H)).json()
        check(cr_new["ok"] is True and cr_pid and cr_new["advanced"] is True
              and "резонанс" in (cr_new["project"]["artifact"] or "").lower()
              and len(cr_new["project"]["steps"]) >= 2
              and cr_adv["ok"] is True and cr_adv["id"] == cr_pid
              and cr_auto["ok"] is True,
              "POST /api/creative_step создаёт и продвигает творческий мини-проект")

        cr_del = (await c.post("/api/creative_delete", json={"id": cr_pid}, headers=H)).json()
        cr_del_miss = await c.post("/api/creative_delete", json={"id": 999999}, headers=H)
        check(cr_del["ok"] is True
              and store.val("SELECT id FROM creative_projects WHERE id=?", cr_pid) is None
              and store.val("SELECT id FROM workspace_items WHERE instance_id=? AND slot='creative' AND key=?", iid, f"proj:{cr_pid}") is None
              and cr_del_miss.status_code == 404,
              "POST /api/creative_delete удаляет проект и очищает его запись в workspace_items")

        # Оставим один творческий проект для проверки GET /api/mind
        cr_keep = (await c.post("/api/creative_step", json={"title": "Этюд о радиоволнах", "kind": "experiment"}, headers=H)).json()
        cr_keep_id = cr_keep["id"]

        # 35. POST /api/fact_check (по тексту и по id) и POST /api/claim_delete
        fc_txt = (await c.post("/api/fact_check", json={"claim": "Скорость света в вакууме 299792458 м/с"}, headers=H)).json()
        fc_id1 = fc_txt["claim"]["id"]
        ep_eng = EpistemicVigilance(store, clock)
        cl_rec = ep_eng.record_claim(iid, "Звук распространяется в воздухе со скоростью 343 м/с", source_kind="user_claim")
        fc_by_id = (await c.post("/api/fact_check", json={"id": cl_rec["id"]}, headers=H)).json()
        fc_empty = await c.post("/api/fact_check", json={"claim": "  "}, headers=H)
        check(fc_txt["ok"] is True and fc_txt["claim"]["status"] == "verified" and fc_txt["claim"]["reliability"] >= 0.65
              and fc_by_id["ok"] is True and fc_by_id["claim"]["id"] == cl_rec["id"] and fc_by_id["claim"]["status"] == "verified"
              and fc_empty.status_code == 400,
              "POST /api/fact_check проверяет утверждения по тексту и по id")

        cl_del = (await c.post("/api/claim_delete", json={"id": fc_id1}, headers=H)).json()
        cl_del_miss = await c.post("/api/claim_delete", json={"id": 999999}, headers=H)
        check(cl_del["ok"] is True and store.val("SELECT id FROM epistemic_claims WHERE id=?", fc_id1) is None
              and cl_del_miss.status_code == 404,
              "POST /api/claim_delete удаляет утверждение и возвращает 404 для отсутствующего")

        # 36. AffectiveMemory + POST /api/affect_delete
        af_eng = AffectiveMemory(store, clock)
        af_keep_id = af_eng.tag(iid, "concept", "эффект доплера", label="Эффект Доплера", valence=0.72, arousal=0.5, note="красивая физика")
        af_del_id = af_eng.tag(iid, "topic", "шум в блоке питания", label="Шум БП", valence=-0.55, arousal=0.6, note="раздражает фон")
        af_del = (await c.post("/api/affect_delete", json={"id": af_del_id}, headers=H)).json()
        af_del_miss = await c.post("/api/affect_delete", json={"id": 999999}, headers=H)
        check(af_del["ok"] is True and store.val("SELECT id FROM affective_tags WHERE id=?", af_del_id) is None
              and store.val("SELECT id FROM affective_tags WHERE id=?", af_keep_id) == af_keep_id
              and af_del_miss.status_code == 404,
              "POST /api/affect_delete удаляет только указанный аффективный маркер")

        # 37. POST /api/diag_run (проблемные модели, budget_scale < 1.0, 7-дневная история)
        t_now = clock.time()
        # Добавим вчерашнюю запись в diagnostics_log для многодневного спарклайна
        prev_day = clock.local(t_now - 86400).strftime("%Y-%m-%d")
        store.run(
            "INSERT INTO diagnostics_log(instance_id, day, audit_errors, audit_oddities, llm_calls, llm_fail_rate, "
            "avg_mood_v, avg_mood_a, pred_errors, skill_success_rate, budget_scale, problem_models, summary, ts) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            iid, prev_day, 0, 1, 12, 0.08, 0.35, 0.4, 1, 0.85, 1.0, "[]", "вчера спокойно", t_now - 86400,
        )
        # Симулируем всплеск 503 у модели flaky-llm
        for i in range(18):
            store.run(
                "INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
                "VALUES(?,?,?,?,0,1.2,10,0,?)",
                t_now - 60 - i, "smart", "flaky-llm", "main", "HTTP 503 Service Unavailable",
            )
        diag_res = (await c.post("/api/diag_run", json={}, headers=H)).json()
        check(diag_res["ok"] is True and diag_res["latest"] is not None
              and "flaky-llm" in diag_res["latest"]["problem_models"]
              and diag_res["budget_scale"] < 1.0
              and len(diag_res["timeline"]) >= 2,
              f"POST /api/diag_run выявляет проблемные модели, снижает budget_scale ({diag_res['budget_scale']}) и строит timeline")

        # 38. Наполняем интересы, социальный граф и проверяем обогащённый GET /api/mind
        nar_eng = NarrativeIdentity(store, clock)
        nar_eng.touch_interest(iid, "Эффект Доплера и акустика", delta=0.35, origin="study")
        u_bob = mind.ident.user_for("telegram", "555", "Борис")
        grp_cid = store.run(
            "INSERT INTO convs(instance_id, kind, user_id, title, state, created) VALUES(?,?,?,?,?,?)",
            iid, "group", None, "Радиокружок", "{}", t_now,
        )
        soc_eng = SocialGraph(store, clock, ident=mind.ident)
        for _ in range(3):
            soc_eng.observe_group_message(
                iid, grp_cid, owner_uid, "Алекс",
                "Спасибо, резистор и конденсатор по схеме заработали отлично!",
                reply_to_user_id=u_bob,
            )
        mind_w3 = (await c.get("/api/mind", headers=H)).json()
        check(len(mind_w3["affective_tags"]) >= 1
              and len(mind_w3["chapters"]) >= 1
              and len(mind_w3["interests"]) >= 1
              and len(mind_w3["epistemic_claims"]) >= 1
              and len(mind_w3["creative_projects"]) >= 1
              and len(mind_w3["social_graph"]["edges"]) >= 1
              and len(mind_w3["social_graph"]["profiles"]) >= 1
              and mind_w3["social_graph"]["profiles"][0]["conv_title"] == "Радиокружок"
              and mind_w3["diagnostics"]["latest"] is not None
              and len(mind_w3["diagnostics"]["timeline"]) >= 2
              and mind_w3["budget_scale"] < 1.0,
              "GET /api/mind возвращает все обогащённые Wave 3 данные (affect, chapters, interests, claims, creative, social_graph, diagnostics, budget_scale)")

        # 39. GET /api/mind_graph: узлы всех 5 типов, рёбра (concept_links, hypothesis->concept, interest->concept, affect->concept), timeline и кап <= 60
        c_wave_id = learn_eng.learn_concept(iid, "Звуковые волны", summary="Механические колебания в среде", domain="science")
        learn_eng.link_concepts(iid, doppler_id, c_wave_id, relation="part_of", note="акустика")
        reas_eng.propose(iid, "science", "Эффект Доплера применим и к свету", prediction="красное смещение", confidence=0.8, concept_id=doppler_id)
        mind.cognition.beliefs.add_or_reinforce(iid, "science", "Эффект Доплера удобно проверять на сирене", confidence=0.82)

        mg = (await c.get("/api/mind_graph", headers=H)).json()
        mg_kinds = {n["kind"] for n in mg["nodes"]}
        mg_rels = {e["relation"] for e in mg["edges"]}
        affect_nodes = [n for n in mg["nodes"] if n["kind"] == "affect"]
        concept_nodes = [n for n in mg["nodes"] if n["kind"] == "concept"]
        tl_fields = ("day", "avg_mood_v", "avg_mood_a", "pred_errors", "llm_calls", "llm_fail_rate", "budget_scale", "audit_errors", "audit_oddities")
        check(mg_kinds == {"concept", "belief", "hypothesis", "interest", "affect"}
              and len(mg["nodes"]) <= 60
              and all(k in concept_nodes[0] for k in ("id", "kind", "label", "domain", "score", "detail", "gaps", "meta"))
              and "valence" in affect_nodes[0]
              and {"part_of", "tests", "interest", "affect"} <= mg_rels
              and len(mg["timeline"]) >= 2
              and all(f in mg["timeline"][-1] for f in tl_fields),
              "GET /api/mind_graph возвращает 5 типов узлов, рёбра concept_links/tests/interest/affect и 7-дневный timeline")

        # Проверяем жёсткий кап <= 60 узлов при большом количестве уникальных записей во всех 5 категориях
        alpha = "абвгдежзиклмнопрстуфхцчшщэюя"
        for idx in range(28):
            tag = alpha[idx % len(alpha)] + alpha[(idx * 7) % len(alpha)] + alpha[(idx * 13) % len(alpha)]
            learn_eng.learn_concept(iid, f"Термин {tag} альфа", summary="тестовое понятие", domain="general")
        for idx in range(16):
            tag = alpha[idx % len(alpha)] + alpha[(idx * 5) % len(alpha)] + alpha[(idx * 11) % len(alpha)]
            mind.cognition.beliefs.add_or_reinforce(iid, "general", f"Правило {tag} бета проверять всегда", confidence=0.6)
        for idx in range(12):
            tag = alpha[idx % len(alpha)] + alpha[(idx * 3) % len(alpha)] + alpha[(idx * 9) % len(alpha)]
            reas_eng.propose(iid, "science", f"Гипотеза {tag} гамма подтверждается", confidence=0.55)
        for idx in range(10):
            tag = alpha[idx % len(alpha)] + alpha[(idx * 4) % len(alpha)] + alpha[(idx * 8) % len(alpha)]
            nar_eng.touch_interest(iid, f"Увлечение {tag} дельта", delta=0.2)
            af_eng.tag(iid, "topic", f"маркер_{tag}", label=f"Эмоция {tag}", valence=0.4)
        mg_big = (await c.get("/api/mind_graph", headers=H)).json()
        check(len(mg_big["nodes"]) == 60,
              f"GET /api/mind_graph жёстко ограничивает число узлов <= 60 (получено {len(mg_big['nodes'])})")

        # 40. CSRF защита на всех 8 новых POST-эндпоинтах Wave 3
        csrf_w3_eps = [
            ("/api/calc", {"code": "1 + 1"}),
            ("/api/chapter_now", {}),
            ("/api/creative_step", {"title": "csrf proj"}),
            ("/api/creative_delete", {"id": cr_keep_id}),
            ("/api/fact_check", {"claim": "csrf claim"}),
            ("/api/claim_delete", {"id": cl_rec["id"]}),
            ("/api/affect_delete", {"id": af_keep_id}),
            ("/api/diag_run", {}),
        ]
        csrf_w3_st = [(await c.post(ep, json=payload)).status_code for ep, payload in csrf_w3_eps]
        check(all(st == 403 for st in csrf_w3_st),
              f"CSRF отклоняет все {len(csrf_w3_eps)} новых POST-эндпоинтов Wave 3 без заголовка (403)")

        # 41. Кросс-инстанс изоляция instance_id для creative, epistemic_claims, affective_tags и mind_graph
        cr_eng = CreativeStudio(store, clock)
        other_cr_id = cr_eng.create(other_iid, "Чужой творческий проект", kind="story")
        other_cl = ep_eng.record_claim(other_iid, "Чужое утверждение другого инстанса", source_kind="user_claim")
        other_af_id = af_eng.tag(other_iid, "topic", "чужой секретный маркер", label="Чужой маркер", valence=-0.8)
        nar_eng.touch_interest(other_iid, "Чужой секретный интерес", delta=0.4)

        r_ocr_step = await c.post("/api/creative_step", json={"id": other_cr_id}, headers=H)
        r_ocr_del = await c.post("/api/creative_delete", json={"id": other_cr_id}, headers=H)
        r_ocl_fc = await c.post("/api/fact_check", json={"id": other_cl["id"]}, headers=H)
        r_ocl_del = await c.post("/api/claim_delete", json={"id": other_cl["id"]}, headers=H)
        r_oaf_del = await c.post("/api/affect_delete", json={"id": other_af_id}, headers=H)
        mg_iso = (await c.get("/api/mind_graph", headers=H)).json()
        mind_iso = (await c.get("/api/mind", headers=H)).json()
        leaked = (
            any("Чужой" in n["label"] for n in mg_iso["nodes"])
            or any(p["id"] == other_cr_id for p in mind_iso["creative_projects"])
            or any(cl["id"] == other_cl["id"] for cl in mind_iso["epistemic_claims"])
            or any(a["id"] == other_af_id for a in mind_iso["affective_tags"])
        )
        check(r_ocr_step.status_code == 404 and r_ocr_del.status_code == 404
              and r_ocl_fc.status_code == 404 and r_ocl_del.status_code == 404
              and r_oaf_del.status_code == 404
              and store.val("SELECT id FROM creative_projects WHERE id=?", other_cr_id) == other_cr_id
              and store.val("SELECT id FROM epistemic_claims WHERE id=?", other_cl["id"]) == other_cl["id"]
              and store.val("SELECT id FROM affective_tags WHERE id=?", other_af_id) == other_af_id
              and not leaked,
              "изоляция instance_id: чужие проекты, утверждения, аффект и узлы графа нельзя читать, менять или удалять")

        # ---------- Слой 9 (Deep AGI Wave 3): 8 новых систем, 9 POST-эндпоинтов, CSRF и изоляция ----------
        # 42. UI-токены для всех 8 новых тумблеров, 2 конфигов, подвкладки «Системы» и кнопок управления
        deep_ui_tokens = (
            "Шина событий разума",
            "Режим System 2",
            "Deep Research",
            "Ритмы и календарь",
            "Калибровка стиля",
            "Чтение ссылок/документов",
            "Obsidian Vault",
            "Реестр инструментов",
            "agi.max_research_day",
            "agi.research_hops",
            "Системы",
            "Исследовать",
            "Загрузить в память",
            "Калибровать сейчас",
            "Откатить",
            "Синхронизировать",
            "Экспорт",
        )
        check(all(tok in html_page for tok in deep_ui_tokens),
              "UI содержит все 8 новых Deep AGI тумблеров, research-конфиги, подвкладку «Системы» и элементы управления")

        # 43. GET /api/mind при cognition=None всегда возвращает все 7 новых ключей Deep AGI
        deep_keys = ("event_bus", "research", "prospective", "calibration", "ingested_docs", "vault", "tools")
        check(all(k in m_none for k in deep_keys)
              and isinstance(m_none["event_bus"], dict)
              and "recent" in m_none["event_bus"] and "stats" in m_none["event_bus"]
              and isinstance(m_none["research"], dict) and "sessions" in m_none["research"]
              and isinstance(m_none["prospective"], dict) and "items" in m_none["prospective"]
              and isinstance(m_none["calibration"], dict)
              and "current" in m_none["calibration"] and "history" in m_none["calibration"]
              and isinstance(m_none["ingested_docs"], dict) and "docs" in m_none["ingested_docs"]
              and isinstance(m_none["vault"], dict) and "dir" in m_none["vault"]
              and isinstance(m_none["tools"], list) and len(m_none["tools"]) >= 7,
              "GET /api/mind при cognition=None всегда возвращает event_bus, research, prospective, calibration, ingested_docs, vault, tools")

        # 44. Все 8 новых Deep AGI тумблеров через POST /api/mind_toggle
        deep_toggles = (
            "agi.event_bus", "agi.system2", "agi.deep_research", "agi.prospective",
            "agi.calibration", "agi.ingestion", "agi.vault", "agi.tools",
        )
        deep_tog_ok = True
        for tk in deep_toggles:
            r_off = (await c.post("/api/mind_toggle", json={"key": tk, "on": False}, headers=H)).json()
            r_on = (await c.post("/api/mind_toggle", json={"key": tk, "on": True}, headers=H)).json()
            if not (r_off["ok"] and r_off["toggles"][tk] is False and r_on["ok"] and r_on["toggles"][tk] is True):
                deep_tog_ok = False
        check(deep_tog_ok, "POST /api/mind_toggle переключает все 8 новых Deep AGI тумблеров")

        # 45. Клампинг agi.max_research_day [0, 6] и agi.research_hops [1, 4]
        r_res_lo = (await c.post("/api/mind_config", json={"config": {
            "agi.max_research_day": -5, "agi.research_hops": 0,
        }}, headers=H)).json()
        r_res_hi = (await c.post("/api/mind_config", json={"config": {
            "agi.max_research_day": 99, "agi.research_hops": 99,
        }}, headers=H)).json()
        check(r_res_lo["ok"] and r_res_lo["config"]["agi.max_research_day"] == 0 and r_res_lo["config"]["agi.research_hops"] == 1
              and r_res_hi["ok"] and r_res_hi["config"]["agi.max_research_day"] == 6 and r_res_hi["config"]["agi.research_hops"] == 4
              and store.setting("agi.max_research_day") == "6" and store.setting("agi.research_hops") == "4",
              "POST /api/mind_config жёстко клампит agi.max_research_day [0,6] и agi.research_hops [1,4]")
        await c.post("/api/mind_config", json={"config": {"agi.max_research_day": 2, "agi.research_hops": 3}}, headers=H)

        # 46. POST /api/research_now (валидация пустой темы + реальный запуск исследования)
        res_empty = await c.post("/api/research_now", json={"topic": "   "}, headers=H)
        res_ok = (await c.post("/api/research_now", json={"topic": "Квазары", "max_hops": 2}, headers=H)).json()
        check(res_empty.status_code == 400
              and res_ok["ok"] is True and res_ok["session"] is not None
              and res_ok["session"]["status"] == "done"
              and res_ok["session"]["hops"] >= 1
              and "Квазары" in (res_ok["session"]["concepts_created"] or [])
              and "аккрец" in (res_ok["session"]["summary"] or "").lower()
              and store.val("SELECT COUNT(*) FROM research_sessions WHERE instance_id=?", iid) >= 1,
              "POST /api/research_now отклоняет пустую тему (400) и проводит многошаговое исследование с сохранением понятий")

        # 47. POST /api/ingest (пустой запрос 400, SSRF 400, текст + дедупликация, URL через stub fetcher)
        ing_empty = await c.post("/api/ingest", json={}, headers=H)
        ing_ssrf = await c.post("/api/ingest", json={"url": "http://127.0.0.1/admin"}, headers=H)
        sample_doc = (
            "# Фотоника\n"
            "Фотоника изучает генерацию, передачу и детектирование фотонов. "
            "Скорость света в вакууме равна 299792458 м/с, что задаёт базовый масштаб в оптике."
        )
        ing_txt = (await c.post("/api/ingest", json={
            "text": sample_doc, "title": "Конспект по фотонике", "source_type": "text",
        }, headers=H)).json()
        ing_dup = (await c.post("/api/ingest", json={
            "text": sample_doc, "title": "Конспект по фотонике", "source_type": "text",
        }, headers=H)).json()

        # Проверка ветки url с офлайн-заглушкой fetcher (без реальной сети)
        async def _stub_url_fetch(u):
            html = b"<html><head><title>Optics Note</title></head><body><p>Laser interferometry measures sub-nanometer displacement.</p></body></html>"
            return html, "text/html", u

        had_cog_ing = hasattr(mind.cognition, "ingestion")
        orig_cog_ing = getattr(mind.cognition, "ingestion", None)
        mind.cognition.ingestion = DocumentIngestor(store, clock, fetcher=_stub_url_fetch)
        try:
            ing_url = (await c.post("/api/ingest", json={"url": "https://example.org/optics"}, headers=H)).json()
        finally:
            if had_cog_ing:
                mind.cognition.ingestion = orig_cog_ing
            else:
                delattr(mind.cognition, "ingestion")

        check(ing_empty.status_code == 400
              and ing_ssrf.status_code == 400 and ing_ssrf.json()["ok"] is False
              and ing_txt["ok"] is True and ing_txt["dedup"] is False
              and ing_txt["doc"]["chunks_count"] >= 1
              and "Фотоника" in (ing_txt["doc"]["concepts_extracted"] or [])
              and ing_dup["ok"] is True and ing_dup["dedup"] is True and ing_dup["id"] == ing_txt["id"]
              and ing_url["ok"] is True and ing_url["doc"]["source_type"] == "url",
              "POST /api/ingest отклоняет пустой ввод и SSRF (400), усваивает текст (с дедупликацией) и URL в SM-2")

        # 48. POST /api/prospective_add и POST /api/prospective_delete
        pr_empty = await c.post("/api/prospective_add", json={"title": "  "}, headers=H)
        pr_badkind = await c.post("/api/prospective_add", json={"title": "Тест", "kind": "unknown"}, headers=H)
        pr_ann = (await c.post("/api/prospective_add", json={
            "title": "День запуска Пур", "kind": "anniversary", "schedule": {"month": 11, "day": 10},
        }, headers=H)).json()
        pr_rem = (await c.post("/api/prospective_add", json={
            "title": "Посмотреть звёзды вечером", "kind": "reminder", "when": "2026-11-10 21:00",
        }, headers=H)).json()
        pr_del = (await c.post("/api/prospective_delete", json={"id": pr_rem["id"]}, headers=H)).json()
        pr_del_miss = await c.post("/api/prospective_delete", json={"id": 999999}, headers=H)
        check(pr_empty.status_code == 400 and pr_badkind.status_code == 400
              and pr_ann["ok"] is True and pr_ann["item"]["source"] == "panel"
              and pr_ann["item"]["next_due"] is not None and bool(pr_ann["item"]["next_due_str"])
              and pr_rem["ok"] is True and pr_rem["item"]["next_due"] is not None
              and pr_del["ok"] is True and store.val("SELECT id FROM prospective_items WHERE id=?", pr_rem["id"]) is None
              and pr_del_miss.status_code == 404,
              "POST /api/prospective_add и /api/prospective_delete создают, валидируют и удаляют ритмы/даты")

        # 49. POST /api/calibrate_now и POST /api/calibrate_rollback (предыдущая и явная версия)
        cal_rb_empty = await c.post("/api/calibrate_rollback", json={}, headers=H)
        cal1 = (await c.post("/api/calibrate_now", json={}, headers=H)).json()
        cal2 = (await c.post("/api/calibrate_now", json={}, headers=H)).json()
        cal_rb1 = (await c.post("/api/calibrate_rollback", json={}, headers=H)).json()
        cal_rb2 = (await c.post("/api/calibrate_rollback", json={"version": 2}, headers=H)).json()
        check(cal_rb_empty.status_code == 404
              and cal1["ok"] is True and cal1["calibration"]["version"] == 1
              and cal2["ok"] is True and cal2["calibration"]["version"] == 2
              and cal1["calibration"]["params"] != cal2["calibration"]["params"]
              and cal_rb1["ok"] is True and cal_rb1["calibration"]["version"] == 1
              and cal_rb1["calibration"]["params"] == cal1["calibration"]["params"]
              and cal_rb2["ok"] is True and cal_rb2["calibration"]["version"] == 2
              and cal_rb2["calibration"]["params"] == cal2["calibration"]["params"],
              "POST /api/calibrate_now и /api/calibrate_rollback версионируют стиль и чисто откатываются")

        # 50. POST /api/vault_sync (в tempfile.TemporaryDirectory + защита от path traversal 400)
        vs_bad1 = await c.post("/api/vault_sync", json={"mode": "sync", "dir": "../escape"}, headers=H)
        vs_bad2 = await c.post("/api/vault_sync", json={"mode": "export", "dir": "sub/../../etc"}, headers=H)
        vs_badmode = await c.post("/api/vault_sync", json={"mode": "destroy"}, headers=H)
        with tempfile.TemporaryDirectory() as tmp_vault:
            vs_exp = (await c.post("/api/vault_sync", json={"mode": "export", "dir": tmp_vault}, headers=H)).json()
            md_files = list(Path(tmp_vault).rglob("*.md"))
            # Вносим ручную правку в один из экспортированных файлов понятий и проверяем двусторонний sync
            concept_mds = sorted((Path(tmp_vault) / "concepts").glob("*.md"))
            edited_marker = "Ручная заметка из Obsidian для проверки импорта."
            if concept_mds:
                orig_md = concept_mds[0].read_text(encoding="utf-8")
                patched_md = orig_md.replace("## Понимание\n", f"## Понимание\n{edited_marker} ", 1)
                concept_mds[0].write_text(patched_md, encoding="utf-8", newline="\n")
            vs_sync = (await c.post("/api/vault_sync", json={"mode": "sync", "dir": tmp_vault}, headers=H)).json()
            imported_in_db = store.val(
                "SELECT COUNT(*) FROM concepts WHERE instance_id=? AND summary LIKE ?",
                iid, f"%{edited_marker}%",
            )
        check(vs_bad1.status_code == 400 and vs_bad2.status_code == 400 and vs_badmode.status_code == 400
              and vs_exp["ok"] is True and vs_exp["exported"] >= 1 and len(md_files) >= 1
              and vs_sync["ok"] is True and vs_sync["imported"] >= 1 and int(imported_in_db or 0) >= 1,
              "POST /api/vault_sync блокирует path traversal (400), экспортирует .md и импортирует ручные правки")

        # 51. POST /api/tool_toggle и POST /api/tool_run (включая выключение и confirm-gate)
        tt_miss = await c.post("/api/tool_toggle", json={"name": "no_such_tool", "enabled": False}, headers=H)
        tr_miss = await c.post("/api/tool_run", json={"name": "no_such_tool", "args": {}}, headers=H)
        tr_calc1 = (await c.post("/api/tool_run", json={"name": "calc", "args": {"code": "6 * 7"}}, headers=H)).json()
        tt_off = (await c.post("/api/tool_toggle", json={"name": "calc", "enabled": False}, headers=H)).json()
        tr_dis = (await c.post("/api/tool_run", json={"name": "calc", "args": {"code": "1 + 1"}}, headers=H)).json()
        tt_conf = (await c.post("/api/tool_toggle", json={"name": "calc", "enabled": True, "require_confirm": True}, headers=H)).json()
        tr_need_c = (await c.post("/api/tool_run", json={"name": "calc", "args": {"code": "21 * 2"}}, headers=H)).json()
        tr_with_c = (await c.post("/api/tool_run", json={"name": "calc", "args": {"code": "21 * 2"}, "confirmed": True}, headers=H)).json()
        await c.post("/api/tool_toggle", json={"name": "calc", "enabled": True, "require_confirm": False}, headers=H)
        check(tt_miss.status_code == 404 and tr_miss.status_code == 404
              and tr_calc1["ok"] is True and tr_calc1["result"]["result"] == "42"
              and tt_off["ok"] is True and tt_off["tool"]["enabled"] is False
              and tr_dis["ok"] is False and "tool_disabled" in tr_dis["error"]
              and tt_conf["ok"] is True and tt_conf["tool"]["require_confirm"] is True
              and tr_need_c["ok"] is False and tr_need_c.get("needs_confirm") is True
              and tr_with_c["ok"] is True and tr_with_c["result"]["result"] == "42",
              "POST /api/tool_toggle и /api/tool_run управляют правами, выполняют calc и соблюдают require_confirm")

        # 52. Event Bus + полный обогащённый GET /api/mind для всех 7 новых Deep AGI секций
        eb_eng = CognitiveEventBus(store, clock)
        eb_eng.subscribe("research_done", lambda ev: True, name="narrative_touch")
        eb_eng.emit(iid, "research_done", {"topic": "Квазары"}, source="research")

        mind_deep = (await c.get("/api/mind", headers=H)).json()
        calc_tool_entry = next((t for t in mind_deep["tools"] if t["name"] == "calc"), None)
        check(len(mind_deep["event_bus"]["recent"]) >= 1
              and mind_deep["event_bus"]["stats"]["total"] >= 1
              and "narrative_touch" in (mind_deep["event_bus"]["recent"][0]["handled_by"] or [])
              and len(mind_deep["research"]["sessions"]) >= 1
              and len(mind_deep["prospective"]["items"]) >= 1
              and mind_deep["calibration"]["current"]["version"] == 2
              and len(mind_deep["calibration"]["history"]) >= 2
              and len(mind_deep["ingested_docs"]["docs"]) >= 2
              and isinstance(mind_deep["vault"], dict) and "dir" in mind_deep["vault"]
              and calc_tool_entry is not None and calc_tool_entry["calls_count"] >= 2
              and "research_today" in mind_deep["counters"] and "max_research_day" in mind_deep["counters"],
              "GET /api/mind возвращает заполненные event_bus, research, prospective, calibration, ingested_docs, vault, tools")

        # 53. CSRF защита (403) на всех 9 новых POST-эндпоинтах Deep AGI Wave 3
        csrf_deep_eps = [
            ("/api/research_now", {"topic": "csrf topic"}),
            ("/api/ingest", {"text": "csrf text"}),
            ("/api/prospective_add", {"title": "csrf reminder"}),
            ("/api/prospective_delete", {"id": pr_ann["id"]}),
            ("/api/calibrate_now", {}),
            ("/api/calibrate_rollback", {}),
            ("/api/vault_sync", {"mode": "export"}),
            ("/api/tool_toggle", {"name": "calc", "enabled": False}),
            ("/api/tool_run", {"name": "calc", "args": {"code": "1+1"}}),
        ]
        csrf_deep_st = [(await c.post(ep, json=payload)).status_code for ep, payload in csrf_deep_eps]
        check(all(st == 403 for st in csrf_deep_st),
              f"CSRF отклоняет все {len(csrf_deep_eps)} новых Deep AGI POST-эндпоинтов без заголовка (403)")

        # 54. Кросс-инстанс изоляция instance_id для всех новых Deep AGI таблиц и эндпоинтов
        other_prosp_id = ProspectiveMemory(store, clock).add_item(
            other_iid, "Чужое секретное напоминание", kind="reminder", schedule={"due_ts": clock.time() + 3600}, source="panel"
        )
        eb_eng.emit(other_iid, "research_done", {"topic": "Чужая тайна"}, source="other")
        store.run(
            "INSERT INTO research_sessions(instance_id, topic, status, hops, queries, sources, summary, gaps_left, concepts_created, created, updated) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            other_iid, "Чужое секретное исследование", "done", 1, "[]", "[]", "секрет", "[]", "[]", clock.time(), clock.time(),
        )
        store.run(
            "INSERT INTO ingested_docs(instance_id, source_type, source_ref, content_hash, title, summary, chunks_count, concepts_extracted, ts) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            other_iid, "text", "other", "other-hash-999", "Чужой секретный документ", "секрет", 1, "[]", clock.time(),
        )
        store.run(
            "INSERT INTO style_calibration(instance_id, version, params, metrics, changelog, active, created) "
            "VALUES(?,?,?,?,?,1,?)",
            other_iid, 99, json.dumps({"verbosity": 0.5, "humor": 0.5, "analogy_depth": 0.5, "curiosity_rate": 1.0, "directness": 0.5}),
            "{}", "Чужая калибровка", clock.time(),
        )
        other_tools = ToolRegistry(store, clock)
        other_tools.register_builtin_tools(mind)
        other_tools.set_permission(other_iid, "calc", enabled=False)

        r_opr_del = await c.post("/api/prospective_delete", json={"id": other_prosp_id}, headers=H)
        r_ocal_rb = await c.post("/api/calibrate_rollback", json={"version": 99}, headers=H)
        mind_deep_iso = (await c.get("/api/mind", headers=H)).json()
        owner_calc = next((t for t in mind_deep_iso["tools"] if t["name"] == "calc"), None)
        other_calc_enabled = store.val(
            "SELECT enabled FROM tool_permissions WHERE instance_id=? AND tool_name='calc'", other_iid
        )
        deep_leaked = (
            any(ev.get("payload", {}).get("topic") == "Чужая тайна" for ev in mind_deep_iso["event_bus"]["recent"])
            or any("Чужое" in s.get("topic", "") for s in mind_deep_iso["research"]["sessions"])
            or any(it["id"] == other_prosp_id for it in mind_deep_iso["prospective"]["items"])
            or any(h["version"] == 99 for h in mind_deep_iso["calibration"]["history"])
            or any("Чужой" in d.get("title", "") for d in mind_deep_iso["ingested_docs"]["docs"])
        )
        check(r_opr_del.status_code == 404
              and r_ocal_rb.status_code == 404
              and store.val("SELECT id FROM prospective_items WHERE id=?", other_prosp_id) == other_prosp_id
              and owner_calc is not None and owner_calc["enabled"] is True
              and other_calc_enabled == 0
              and not deep_leaked,
              "изоляция instance_id: чужие события шины, исследования, ритмы, калибровки, документы и права инструментов изолированы")

        # ---------- Слой 10 (Wave 2): Live AGI Model Benchmark & Privacy-First Desktop Vision ----------
        # 55. UI-токены для карточек «Бенчмарк моделей» и «Зрение рабочего стола» + тумблер в Разуме
        w2_ui_tokens = (
            "Бенчмарк моделей",
            "Запустить бенчмарк",
            "Применить рекомендации",
            "Зрение рабочего стола",
            "Включено (приватность)",
            "Только активное окно",
            "Посмотреть экран",
            "Зрение экрана (приватность)",
        )
        check(all(tok in html_page for tok in w2_ui_tokens),
              "UI содержит карточки «Бенчмарк моделей», «Зрение рабочего стола», «Применить рекомендации» и тумблер приватности")

        # 56. GET /api/desktop (по умолчанию OFF) + GET /api/life содержит desktop + POST /api/desktop_inspect заблокирован при OFF
        orig_mind_desktop = getattr(mind, "desktop", None)
        has_mind_desktop = hasattr(mind, "desktop")
        if has_mind_desktop:
            mind.desktop = None
        dv_def = (await c.get("/api/desktop", headers=H)).json()
        lf_dv = (await c.get("/api/life", headers=H)).json()
        dv_ins_off = (await c.post("/api/desktop_inspect", json={"question": "что на экране?"}, headers=H)).json()
        check(dv_def["enabled"] is False
              and dv_def["blocklist_custom"] == ""
              and dv_def["blocklist_count"] >= 20
              and isinstance(lf_dv.get("desktop"), dict) and lf_dv["desktop"]["enabled"] is False
              and dv_ins_off["ok"] is False and dv_ins_off["blocked"] is True
              and "выключ" in (dv_ins_off.get("reason") or "").lower(),
              "GET /api/desktop и GET /api/life по умолчанию OFF, а POST /api/desktop_inspect заблокирован при OFF")

        # 57. POST /api/mind_toggle поддерживает agi.desktop_vision (и до, и после bench-desktop-wiring)
        mt_dv_on = (await c.post("/api/mind_toggle", json={"key": "agi.desktop_vision", "on": True}, headers=H)).json()
        mind_dv_on = (await c.get("/api/mind", headers=H)).json()
        mt_dv_off = (await c.post("/api/mind_toggle", json={"key": "agi.desktop_vision", "on": False}, headers=H)).json()
        mind_dv_off = (await c.get("/api/mind", headers=H)).json()
        check(mt_dv_on["ok"] is True and mt_dv_on["toggles"]["agi.desktop_vision"] is True
              and mind_dv_on["toggles"]["agi.desktop_vision"] is True
              and mt_dv_off["ok"] is True and mt_dv_off["toggles"]["agi.desktop_vision"] is False
              and mind_dv_off["toggles"]["agi.desktop_vision"] is False,
              "POST /api/mind_toggle корректно переключает agi.desktop_vision и отражается в GET /api/mind")

        # 58. POST /api/desktop_toggle: включение, window_only, кламп auto_sec [0, 600] и кастомный блоклист (до 500 симв.)
        dt_lo = (await c.post("/api/desktop_toggle", json={
            "on": True, "window_only": True, "auto_sec": -25, "blocklist": "x" * 620,
        }, headers=H)).json()
        dt_hi = (await c.post("/api/desktop_toggle", json={"auto_sec": 9999}, headers=H)).json()
        dt_ok = (await c.post("/api/desktop_toggle", json={
            "on": True, "window_only": False, "auto_sec": 120, "blocklist": "mysecretapp, бухгалтерия",
        }, headers=H)).json()
        check(dt_lo["ok"] is True and dt_lo["desktop"]["enabled"] is True
              and dt_lo["desktop"]["window_only"] is True
              and dt_lo["desktop"]["auto_interval_sec"] == 0
              and store.setting("desktop.auto_sec") == "120"
              and store.setting("agi.desktop_auto_sec") == "120"
              and len(dt_lo["desktop"]["blocklist_custom"]) == 500
              and dt_hi["desktop"]["auto_interval_sec"] == 600
              and dt_ok["ok"] is True and dt_ok["desktop"]["window_only"] is False
              and dt_ok["desktop"]["auto_interval_sec"] == 120
              and dt_ok["desktop"]["blocklist_custom"] == "mysecretapp, бухгалтерия",
              "POST /api/desktop_toggle включает зрение, клампит auto_sec [0,600] и ограничивает blocklist 500 символами")

        # 59. POST /api/desktop_inspect: успех на обычном окне + блокировка на 1Password и кастомном блоклисте
        cur_win = {"title": "main.py — Visual Studio Code", "process": "Code.exe", "pid": 4242, "supported": True}
        png_bytes = encode_rgb_png(4, 4, bytes([120, 180, 220] * 16))
        capture_calls = []
        vision_calls = []

        class _FakeDesktopVisionLLM:
            def chain(self, role):
                return [("vision-mock", None)] if role == "vision" else []

            async def chat(self, role, messages, **kw):
                vision_calls.append(role)
                return "Открыт редактор кода VS Code с файлом main.py на Python."

        def _fake_capture(max_width=1280, window_only=False):
            capture_calls.append((max_width, window_only))
            return png_bytes

        mind.desktop = DesktopVision(
            store, clock, llm=_FakeDesktopVisionLLM(),
            capture_fn=_fake_capture, window_fn=lambda: dict(cur_win), min_interval_sec=0.0,
        )
        try:
            ins_ok = (await c.post("/api/desktop_inspect", json={"question": "что открыто?"}, headers=H)).json()
            cur_win.update({"title": "1Password — Personal Vault", "process": "1Password.exe"})
            ins_1p = (await c.post("/api/desktop_inspect", json={}, headers=H)).json()
            cur_win.update({"title": "MySecretApp — Payroll 2026", "process": "secret.exe"})
            ins_custom = (await c.post("/api/desktop_inspect", json={}, headers=H)).json()
        finally:
            if has_mind_desktop:
                mind.desktop = orig_mind_desktop
            else:
                delattr(mind, "desktop")
        await c.post("/api/desktop_toggle", json={"on": False, "auto_sec": 0, "blocklist": ""}, headers=H)
        check(ins_ok["ok"] is True and "VS Code" in ins_ok["text"]
              and ins_ok["desktop"]["captures_count"] == 1
              and ins_ok["desktop"]["last_window"]["process"] == "Code.exe"
              and ins_1p["ok"] is False and ins_1p["blocked"] is True
              and "1password" in (ins_1p.get("reason") or "").lower()
              and ins_custom["ok"] is False and ins_custom["blocked"] is True
              and "mysecretapp" in (ins_custom.get("reason") or "").lower()
              and len(capture_calls) == 1 and len(vision_calls) == 1
              and ins_custom["desktop"]["blocked_count"] == 2,
              "POST /api/desktop_inspect описывает обычное окно и жёстко блокирует 1Password и кастомный блоклист без захвата")

        # 60. GET /api/benchmark + валидация POST /api/benchmark_run (пустые модели / >8 моделей / неизвестный набор)
        with tempfile.TemporaryDirectory() as bench_tmp:
            panel._bench_reports_dir = Path(bench_tmp)
            panel._bench_llm_factory = lambda st, cl: _FastBenchMockLLM(st, cl, delay=0.01)
            try:
                b_init = (await c.get("/api/benchmark", headers=H)).json()
                check(b_init["suites"] == {"quick": 5, "agi": 14, "core": 18, "all": 32}
                      and b_init["job"]["running"] is False
                      and b_init["reports"] == [],
                      "GET /api/benchmark возвращает наборы (5/14/18/32), неактивный job и пустой список отчётов")

                r_b_empty1 = await c.post("/api/benchmark_run", json={"models": []}, headers=H)
                r_b_empty2 = await c.post("/api/benchmark_run", json={"models": " ,  "}, headers=H)
                r_b_too_many = await c.post("/api/benchmark_run", json={"models": [f"m{i}" for i in range(9)]}, headers=H)
                r_b_bad_suite = await c.post("/api/benchmark_run", json={"models": ["m1"], "suite": "unknown"}, headers=H)
                check(r_b_empty1.status_code == 400 and r_b_empty2.status_code == 400
                      and r_b_too_many.status_code == 400 and r_b_bad_suite.status_code == 400,
                      "POST /api/benchmark_run отклоняет пустой список моделей, >8 моделей и неизвестный набор (400)")

                # 61. Запуск бенчмарка, защита от параллельного запуска (409), завершение, лидерборд и сохранённый отчёт
                r_b_run = await c.post("/api/benchmark_run", json={
                    "models": "strong-agi, weak-chat",
                    "suite": "quick",
                    "judge_model": "neutral-judge",
                    "repeat": 0,
                }, headers=H)
                b_run = r_b_run.json()
                r_b_conflict = await c.post("/api/benchmark_run", json={"models": ["strong-agi"]}, headers=H)
                if panel._bench_task is not None:
                    await panel._bench_task
                b_done = (await c.get("/api/benchmark", headers=H)).json()
                rep_sum = b_done["job"]["report"]
                rep_name = b_done["job"]["report_name"]
                check(r_b_run.status_code == 200 and b_run["ok"] is True and b_run["job"]["running"] is True
                      and b_run["job"]["repeat"] == 1 and b_run["job"]["total"] == 10
                      and r_b_conflict.status_code == 409
                      and b_done["job"]["running"] is False and b_done["job"]["done"] == 10
                      and bool(rep_name) and rep_sum is not None
                      and [e["model"] for e in rep_sum["leaderboard"]] == ["strong-agi", "weak-chat"]
                      and rep_sum["leaderboard"][0]["agi_score"] > rep_sum["leaderboard"][1]["agi_score"]
                      and rep_sum["recommendations"]["smart"]["model"] == "strong-agi"
                      and len(b_done["reports"]) == 1 and b_done["reports"][0]["name"] == rep_name,
                      f"POST /api/benchmark_run выполняет прогон, отклоняет второй запуск (409), строит лидерборд и сохраняет {rep_name}")

                # 62. GET /api/benchmark_report: валидный отчёт + жёсткая блокировка path traversal (400) и 404
                r_rep_ok = await c.get(f"/api/benchmark_report?name={rep_name}", headers=H)
                rep_ok = r_rep_ok.json()
                r_rep_trav1 = await c.get("/api/benchmark_report?name=../etc", headers=H)
                r_rep_trav2 = await c.get("/api/benchmark_report?name=..\\secret.json", headers=H)
                r_rep_trav3 = await c.get("/api/benchmark_report?name=evil.json", headers=H)
                r_rep_empty = await c.get("/api/benchmark_report?name=", headers=H)
                r_rep_miss = await c.get("/api/benchmark_report?name=benchmark-20990101-000000", headers=H)
                check(r_rep_ok.status_code == 200 and rep_ok["ok"] is True
                      and rep_ok["leaderboard"][0]["model"] == "strong-agi"
                      and len(rep_ok["matrix"]) == 5
                      and r_rep_trav1.status_code == 400 and r_rep_trav2.status_code == 400
                      and r_rep_trav3.status_code == 400 and r_rep_empty.status_code == 400
                      and r_rep_miss.status_code == 404,
                      "GET /api/benchmark_report отдаёт сохранённый отчёт, отклоняет path traversal (400) и отсутствующий файл (404)")

                # 63. POST /api/benchmark_cancel: аккуратно прерывает активный прогон + кламп repeat <= 3
                panel._bench_llm_factory = lambda st, cl: _FastBenchMockLLM(st, cl, delay=0.05)
                r_b_slow = (await c.post("/api/benchmark_run", json={
                    "models": ["strong-agi", "weak-chat"], "suite": "quick", "repeat": 9,
                }, headers=H)).json()
                await asyncio.sleep(0.02)
                r_b_can = (await c.post("/api/benchmark_cancel", json={}, headers=H)).json()
                if panel._bench_task is not None:
                    await panel._bench_task
                b_after_can = (await c.get("/api/benchmark", headers=H)).json()
                check(r_b_slow["ok"] is True and r_b_slow["job"]["repeat"] == 3 and r_b_slow["job"]["total"] == 30
                      and r_b_can["ok"] is True and r_b_can["cancelling"] is True
                      and b_after_can["job"]["running"] is False
                      and b_after_can["job"]["cancelled"] is True
                      and b_after_can["job"]["done"] < b_after_can["job"]["total"],
                      f"POST /api/benchmark_cancel останавливает прогон досрочно ({b_after_can['job']['done']}/{b_after_can['job']['total']}) и клампит repeat до 3")
            finally:
                panel._bench_llm_factory = None
                panel._bench_reports_dir = None

        # 64. CSRF защита (403) на всех 4 новых POST-эндпоинтах (benchmark & desktop)
        csrf_w2_eps = [
            ("/api/benchmark_run", {"models": ["strong-agi"]}),
            ("/api/benchmark_cancel", {}),
            ("/api/desktop_toggle", {"on": True}),
            ("/api/desktop_inspect", {}),
        ]
        csrf_w2_st = [(await c.post(ep, json=payload)).status_code for ep, payload in csrf_w2_eps]
        check(all(st == 403 for st in csrf_w2_st),
              f"CSRF отклоняет все {len(csrf_w2_eps)} новых POST-эндпоинтов benchmark/desktop без заголовка (403)")

        # 65. POST /api/mc_action chat_toggle + UI-строка в index.html
        from pur.platforms.minecraft import MinecraftPlatform
        mc_panel = MinecraftPlatform(port=0, autostart=False)
        mc_panel.mind = mind
        mind.platforms["minecraft"] = mc_panel
        try:
            r_mc_off = (await c.post("/api/mc_action", json={"action": "chat_toggle", "on": False}, headers=H)).json()
            s_off = store.setting("mc.chat")
            l_mc_off = (await c.get("/api/life", headers=H)).json()
            r_mc_on = (await c.post("/api/mc_action", json={"action": "chat_toggle", "on": True}, headers=H)).json()
            s_on = store.setting("mc.chat")
            l_mc_on = (await c.get("/api/life", headers=H)).json()
            check(
                r_mc_off.get("ok") is True and r_mc_off.get("chat_enabled") is False
                and s_off == "0"
                and (l_mc_off.get("minecraft") or {}).get("chat_enabled") is False
                and r_mc_on.get("ok") is True and r_mc_on.get("chat_enabled") is True
                and s_on == "1"
                and (l_mc_on.get("minecraft") or {}).get("chat_enabled") is True
                and "Чат Minecraft → в разум" in html_page,
                "POST /api/mc_action (chat_toggle) переключает mc.chat, отражается в /api/life и UI",
            )
        finally:
            mind.platforms.pop("minecraft", None)
            store.set_setting("mc.chat", None)
    await panel.stop()
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
