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
                  FAST_MODE="0", LLM_API_KEY="x", PANEL_PORT="18787")

import httpx  # noqa: E402

from pur.app import build  # noqa: E402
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

    async def chat(self, role, messages, **kw):
        self._stat(role, self.chain(role)[0][0], self.providers["main"], True, 0.5, 100, 10)
        return await self.fake.chat(role, messages, **kw)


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
    await panel.stop()
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
