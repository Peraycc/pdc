"""Пульт: подпись Telegram, доступ и все запросы API (без сети, поддельная модель).

    python tests/test_panel.py
"""
import asyncio
import hashlib
import hmac
import json
import os
import sys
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
    CognitiveEngine,
    LearningEngine,
    ReasoningEngine,
    SkillLibrary,
    TheoryOfMind,
)
from pur.llm import Gateway, Provider  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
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
    await panel.stop()
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
