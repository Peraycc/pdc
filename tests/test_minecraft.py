"""Интеграция Minecraft-моста с ядром PUR (без игры и сети): python tests/test_minecraft.py"""
import asyncio
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.update(
    OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111",
    OWNER_MC="-_sniper-_", MC_ALLOWED_NAMES="-_sniper-_", MC_ADMIN_NAMES="-_sniper-_",
    FAST_MODE="1", LLM_API_KEY="x", LICHESS_TOKEN="",
)

from pur import config  # noqa: E402
config.OWNER_MC = "-_sniper-_"
config.MC_ALLOWED = {"-_sniper-_"}
config.MC_ADMINS = {"-_sniper-_"}

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.platforms.minecraft import MinecraftPlatform  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


async def main():
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    clock = FakeClock(datetime(2026, 11, 8, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    store = Store(":memory:")
    tg = FakePlatform("telegram")
    mc = MinecraftPlatform(port=0, autostart=False)
    llm = FakeLLM()
    mind, life = build({"telegram": tg, "minecraft": mc}, clock=clock, store=store, llm=llm, search=NoSearch(), rng=random.Random(1))

    mc_task = asyncio.create_task(mc.start())
    await mc.ready.wait()
    check(mc.port > 0, f"мост поднят на порту {mc.port}")

    # 1. Сначала пишем в Telegram (создаётся личка владельца)
    await mind.on_incoming(msg("telegram", "111", "111", "привет, я скоро зайду в майн"))
    await settle(mind, clock)
    tg_cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    check(bool(tg_cid), "личка владельца создана через Telegram")

    # 2. Подключаемся к WS-мосту как Node-клиент и отправляем hello + world_state
    async with aiohttp.ClientSession() as sess:
        async with sess.ws_connect(f"http://127.0.0.1:{mc.port}/ws") as ws:
            await ws.send_json({
                "type": "hello",
                "bot": "Pur",
                "in_world": True,
                "world": "Тест-мир",
                "state": {"hp": 19, "food": 18, "pos": [10, 64, -5], "time": "день", "activity": "стоит", "nearby": ["-_Sniper-_ (3м)"]},
            })
            await asyncio.sleep(0.05)
            check(mc.in_world and mc.world_name == "Тест-мир", "мост принял hello и состояние мира")

            # 3. Игрок в Minecraft пишет в чат → должно попасть в ту же личку и вызвать ответ + mc-действие
            llm.queue.append({
                "thought": "он зовёт в игре",
                "decision": "reply",
                "messages": [{"text": "бегу за тобой"}],
                "actions": [{"type": "mc", "cmd": "follow"}],
            })
            await ws.send_json({
                "type": "chat",
                "player": "-_Sniper-_",
                "text": "пур, пойдём за мной, посмотрим пещеру",
                "dm": False,
                "players_count": 2,
                "msg_id": "m1",
            })

            got = []
            for _ in range(30):
                try:
                    m = await asyncio.wait_for(ws.receive_json(), timeout=0.2)
                    got.append(m)
                    if any(x.get("type") == "say" for x in got) and any(x.get("type") == "command" for x in got):
                        break
                except asyncio.TimeoutError:
                    await settle(mind, clock)

            mc_cid = store.val("SELECT conv_id FROM messages WHERE platform='minecraft' ORDER BY id DESC LIMIT 1")
            check(mc_cid == tg_cid, f"единая личка TG ↔ Minecraft (conv_id={mc_cid})")
            sys_prompt = llm.calls[-1][1][0]["content"]
            check("Твоё игровое тело сейчас в мире Minecraft («Тест-мир»)" in sys_prompt and "координаты (10, 64, -5)" in sys_prompt,
                  "телеметрия тела попала в system_prompt")
            check(any(x.get("type") == "say" and "бегу за тобой" in x.get("text", "") for x in got),
                  "ответ ядра ушёл обратно в чат Minecraft")
            check(any(x.get("type") == "command" and x.get("cmd") == "follow" for x in got),
                  "действие mc:follow ушло в игровой клиент")

            # 4. Админ-команда !status из чата Minecraft
            await ws.send_json({
                "type": "chat",
                "player": "-_Sniper-_",
                "text": "!status",
                "dm": False,
                "players_count": 2,
                "msg_id": "m2",
            })
            status_msg = None
            for _ in range(20):
                try:
                    m = await asyncio.wait_for(ws.receive_json(), timeout=0.2)
                    if m.get("type") == "say" and "отношение:" in m.get("text", ""):
                        status_msg = m["text"]
                        break
                except asyncio.TimeoutError:
                    await asyncio.sleep(0.05)
            check(bool(status_msg), "команда !status работает из Minecraft")

            # 5. Когда бот выходит из мира, доставка автоматически переключается на Telegram
            await ws.send_json({"type": "world_state", "bot": "Pur", "in_world": False, "world": "", "state": {}})
            await asyncio.sleep(0.05)
            tc = mind.target_chat(tg_cid)
            check(tc and tc["platform"] == "telegram", f"после выхода из мира доставка вернулась в Telegram ({tc and tc['platform']})")

    await mc.stop()
    await mc_task
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
