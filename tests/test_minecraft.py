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
from pur.platforms.minecraft import ALLOWED_CMDS, MinecraftPlatform  # noqa: E402
from pur.store import Store  # noqa: E402
from test_core import FakeLLM, FakePlatform, NoSearch, msg, settle  # noqa: E402


async def main():
    random.seed(7)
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
            check(any(x.get("type") == "say" and ("бегу" in x.get("text", "") or "тобо" in x.get("text", "")) for x in got),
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

            # 5. Обогащённая телеметрия (describe_status / prompt_block)
            await ws.send_json({
                "type": "world_state",
                "bot": "Pur",
                "in_world": True,
                "world": "Тест-мир",
                "state": {
                    "health": 14,
                    "food": 16,
                    "pos": [42, 12, -108],
                    "dimension": "the_nether",
                    "isNight": True,
                    "weather": "thunder",
                    "mode": "guard",
                    "task": {"name": "mine", "detail": "железо"},
                    "equipped": {"hand": "iron_pickaxe", "offhand": "shield", "armor": ["iron_helmet", "iron_chestplate"]},
                    "inventory": [{"name": "oak_log", "count": 12}, {"name": "torch", "count": 24}],
                    "threats": ["creeper (6м)"],
                    "nearby": ["-_Sniper-_ (4м)"],
                    "places": ["база", "шахта"],
                    "recoverableDeath": {"pos": [40, 12, -100]},
                },
            })
            await asyncio.sleep(0.05)
            desc = mc.describe_status()
            check(
                "здоровье 14/20" in desc
                and "мир: незер" in desc
                and "ночь" in desc
                and "гроза" in desc
                and "режим: охрана" in desc
                and "задача: mine (железо)" in desc
                and "iron_pickaxe" in desc
                and "oak_log x12" in desc
                and "угрозы: creeper (6м)" in desc
                and "места: база, шахта" in desc
                and "можно вернуть вещи со смерти (40, 12, -100)" in desc,
                "describe_status форматирует все поля новой телеметрии",
            )

            # 6. Расширенные команды ALLOWED_CMDS и валидация полей
            expected_cmds = {
                "come", "rush", "follow", "stop", "explore", "goto",
                "gather", "mine", "make", "smelt", "build",
                "give", "deposit", "withdraw",
                "attack", "hunt", "guard",
                "eat", "equip", "sleep",
                "set_place", "go_place", "recover",
            }
            check(ALLOWED_CMDS == expected_cmds, f"ALLOWED_CMDS содержит все 23 команды ({len(ALLOWED_CMDS)})")

            check(not await mc.exec_action({"cmd": "unknown_cmd"}), "неизвестная команда отклоняется")
            check(not await mc.exec_action({"cmd": "goto", "x": 10, "y": 64}), "goto без z отклоняется")
            check(not await mc.exec_action({"cmd": "gather"}), "gather без item отклоняется")
            check(not await mc.exec_action({"cmd": "build"}), "build без structure отклоняется")
            check(not await mc.exec_action({"cmd": "set_place"}), "set_place без place отклоняется")

            actions_to_send = [
                {"cmd": "gather", "item": "oak_log", "count": 8},
                {"cmd": "mine", "target": "diamond", "count": 3},
                {"cmd": "make", "item": "iron_pickaxe", "count": 1},
                {"cmd": "build", "structure": "bridge", "count": 6},
                {"cmd": "set_place", "place": "база"},
                {"cmd": "goto", "x": -12.4, "y": 64.9, "z": 100.1},
                {"cmd": "recover"},
            ]
            for act_obj in actions_to_send:
                ok_act = await mc.exec_action(act_obj)
                check(ok_act, f"exec_action({act_obj['cmd']}) отправлена")

            cmd_pkts = []
            for _ in range(len(actions_to_send) + 4):
                try:
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=0.15)
                    if pkt.get("type") == "command":
                        cmd_pkts.append(pkt)
                        if len(cmd_pkts) >= len(actions_to_send):
                            break
                except asyncio.TimeoutError:
                    break

            check(
                any(p.get("cmd") == "gather" and p.get("item") == "oak_log" and p.get("count") == 8 for p in cmd_pkts)
                and any(p.get("cmd") == "mine" and p.get("target") == "diamond" and p.get("count") == 3 for p in cmd_pkts)
                and any(p.get("cmd") == "build" and p.get("structure") == "bridge" and p.get("count") == 6 for p in cmd_pkts)
                and any(p.get("cmd") == "set_place" and p.get("place") == "база" for p in cmd_pkts)
                and any(p.get("cmd") == "goto" and (p.get("x"), p.get("y"), p.get("z")) == (-12, 65, 100) for p in cmd_pkts)
                and any(p.get("cmd") == "recover" for p in cmd_pkts),
                "все поля команд (item, target, count, structure, place, x/y/z) передаются по WS",
            )

            # 7. События (type='event'): реакция Mind, журнал, кулдаун и защита от петли mc-действий
            llm.queue.append({
                "thought": "меня убили, надо сказать и НЕ зациклиться",
                "decision": "reply",
                "messages": [{"text": "ай, меня завалили у лавы"}],
                # даже если модель попытается вызвать mc внутри реакции на событие — мост обязан подавить это!
                "actions": [{"type": "mc", "cmd": "recover"}],
            })
            await ws.send_json({
                "type": "event",
                "bot": "Pur",
                "world": "Тест-мир",
                "kind": "death",
                "pos": [42, 12, -108],
                "cause": "lava",
            })
            ev_pkts = []
            for _ in range(25):
                try:
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=0.15)
                    ev_pkts.append(pkt)
                    if pkt.get("type") == "say" and ("завалили" in pkt.get("text", "") or "лав" in pkt.get("text", "")):
                        break
                except asyncio.TimeoutError:
                    await settle(mind, clock)

            check(
                any(p.get("type") == "say" and ("завалили" in p.get("text", "") or "лав" in p.get("text", "")) for p in ev_pkts),
                "событие death вызвало живую реплику Пур в чате игры",
            )
            check(
                not any(p.get("type") == "command" and p.get("cmd") == "recover" for p in ev_pkts),
                "защита от петли: mc-действие внутри реакции на событие подавлено",
            )
            ev_in_db = store.val("SELECT COUNT(*) FROM events WHERE source='minecraft' AND told=1")
            check(ev_in_db == 1, f"событие записано в журнал жизни с told=1 ({ev_in_db})")

            # Повторный death сразу (внутри 15с кулдауна) должен игнорироваться
            calls_before = len(llm.calls)
            await ws.send_json({"type": "event", "bot": "Pur", "kind": "death", "pos": [42, 12, -108]})
            await asyncio.sleep(0.1)
            await settle(mind, clock)
            check(len(llm.calls) == calls_before, "повторное событие death внутри кулдауна подавлено")

            # После продвижения часов за кулдаун + событие task_done проходит штатно
            clock.advance(20)
            llm.queue.append({
                "thought": "нарубила дерево",
                "decision": "reply",
                "messages": [{"text": "готово, нарубила дуба"}],
                "actions": [],
            })
            await ws.send_json({
                "type": "event",
                "bot": "Pur",
                "kind": "task_done",
                "task": "gather",
                "item": "oak_log",
                "count": 8,
            })
            done_say = False
            for _ in range(25):
                try:
                    pkt = await asyncio.wait_for(ws.receive_json(), timeout=0.15)
                    if pkt.get("type") == "say" and ("нарубила" in pkt.get("text", "") or "дуб" in pkt.get("text", "") or "готово" in pkt.get("text", "")):
                        done_say = True
                        break
                except asyncio.TimeoutError:
                    await settle(mind, clock)
            check(done_say, "событие task_done обработано и озвучено в чате")

            # Защита от петли при decision == 'silent' + mc-действии в событии (spawn без await внутри Mind.act)
            llm.queue.append({
                "thought": "промолчу, но проверю подавление mc",
                "decision": "silent",
                "messages": [],
                "actions": [{"type": "mc", "cmd": "recover"}],
            })
            await ws.send_json({
                "type": "event",
                "bot": "Pur",
                "kind": "low_hp",
                "health": 5,
            })
            await settle(mind, clock)
            await asyncio.sleep(0.08)
            leaked_silent_cmd = False
            try:
                pkt = await asyncio.wait_for(ws.receive_json(), timeout=0.12)
                if pkt.get("type") == "command" and pkt.get("cmd") == "recover":
                    leaked_silent_cmd = True
            except asyncio.TimeoutError:
                pass
            check(not leaked_silent_cmd, "защита от петли при decision='silent' также подавляет mc-действие")

            # Эхо собственной реплики бота игнорируется
            calls_before_echo = len(llm.calls)
            await ws.send_json({"type": "chat", "player": "Pur", "text": "готово, нарубила дуба", "dm": False, "players_count": 2})
            await asyncio.sleep(0.08)
            await settle(mind, clock)
            check(len(llm.calls) == calls_before_echo, "собственные сообщения бота в чате не вызывают самоответ")

            # 8. Когда бот выходит из мира, доставка автоматически переключается на Telegram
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
