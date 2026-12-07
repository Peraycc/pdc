"""Платформа Minecraft: локальный WebSocket-мост к Node-клиенту (minecraft/).

Ядро поднимает сервер 127.0.0.1:MC_PORT (/ws), при MC_AUTOSTART=1 само запускает node src/index.js.
Пока бот в LAN-мире (in_world=True), сообщения из игры приходят в единую личку/группу Пур 01,
а ответы и физические команды движения (mc) уходят обратно в игру. Когда мир закрыт, доставка
автоматически переключается на Telegram/Discord.
"""
import asyncio
import json
import logging
import os
import shutil
import time
import uuid

from aiohttp import WSMsgType, web

from .. import config, prompts
from .base import Incoming, Platform

log = logging.getLogger("mc")

ALLOWED_CMDS = {
    "come", "rush", "follow", "stop", "explore", "goto",
    "gather", "mine", "make", "smelt", "build",
    "give", "deposit", "withdraw",
    "attack", "hunt", "guard",
    "eat", "equip", "sleep",
    "set_place", "go_place", "recover",
}

EVENT_COOLDOWNS = {
    "death": 15.0,
    "low_hp": 45.0,
    "task_done": 8.0,
    "task_failed": 8.0,
    "station_inspected": 5.0,
}
IMPORTANT_EVENTS = {"death", "low_hp", "task_done", "task_failed"}

DIM_RU = {
    "overworld": "верхний мир",
    "minecraft:overworld": "верхний мир",
    "the_nether": "незер",
    "minecraft:the_nether": "незер",
    "nether": "незер",
    "the_end": "энд",
    "minecraft:the_end": "энд",
    "end": "энд",
}
WEATHER_RU = {
    "rain": "дождь",
    "thunder": "гроза",
    "thunderstorm": "гроза",
}
MODE_RU = {
    "free": "свободно",
    "follow": "за хозяином",
    "stay": "ждёт на месте",
    "guard": "охрана",
}


def _split_chunks(text: str, limit: int = 230) -> list[str]:
    clean = " ".join((text or "").replace("\r", " ").replace("\n", " ").split())
    if not clean:
        return []
    out, cur = [], ""
    for w in clean.split(" "):
        if cur and len(cur) + 1 + len(w) > limit:
            out.append(cur)
            cur = ""
        while len(w) > limit:
            out.append(w[:limit])
            w = w[limit:]
        cur = f"{cur} {w}".strip() if cur else w
    if cur:
        out.append(cur)
    return out


class MinecraftPlatform(Platform):
    name = "minecraft"
    limit = 240
    fast_typing = True

    def __init__(self, port=None, autostart=None, token=None):
        super().__init__()
        self.port = config.MC_PORT if port is None else int(port)
        self.autostart = config.MC_AUTOSTART if autostart is None else bool(autostart)
        self.token = config.MC_TOKEN if token is None else token
        self.mind = None  # заполняется в app.build()
        self.ready = asyncio.Event()
        self.ws = None
        self.in_world = False
        self.world_name = ""
        self.bot_name = config.MC_BOT_NAME
        self.state = {}
        self.reply_mode = {}  # chat_id -> ("dm"|"public", player_name)
        self.last_events = []
        self._event_cd = {}
        self._handling_event = False
        self.pending_skills: dict[str, asyncio.Future] = {}
        self.active_skill: dict | None = None
        self._abort_callbacks: list = []
        self._proc = None
        self._sup_task = None
        self._stop = asyncio.Event()
        self._runner = None

    def is_chat_enabled(self) -> bool:
        if self.mind is not None and getattr(self.mind, "store", None) is not None:
            raw = self.mind.store.setting("mc.chat")
            if raw is not None and str(raw).strip() != "":
                return str(raw).strip().lower() not in ("0", "false", "off", "no")
        return bool(config.MC_CHAT)

    def is_active_play(self) -> bool:
        if not (self.ws is not None and not self.ws.closed and self.in_world):
            return False
        if not self.is_chat_enabled():
            return False
        if self.mind is not None:
            iid = self.mind.owner_instance()
            if iid:
                if self.mind.asleep(iid):
                    return False
                if not self.mind.fast and self.mind.sim:
                    _, _, mode = self.mind.sim.availability(iid, self.mind.now())
                    if mode in ("asleep", "none"):
                        return False
        return True

    def can_deliver(self, chat_ext: str = "") -> bool:
        return self.is_active_play()

    async def start(self):
        app = web.Application()
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_get("/status", self._handle_status)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        sockets = getattr(site._server, "sockets", None) or []
        if sockets:
            self.port = sockets[0].getsockname()[1]
        self.ready.set()
        log.info("мост Minecraft: ws://127.0.0.1:%d/ws", self.port)

        entry = config.ROOT / "minecraft" / "src" / "index.js"
        if self.autostart and entry.exists():
            self._sup_task = asyncio.create_task(self._supervise_node(entry), name="mc-node")

        await self._stop.wait()

    async def stop(self):
        self._stop.set()
        if self._sup_task:
            self._sup_task.cancel()
            try:
                await self._sup_task
            except asyncio.CancelledError:
                pass
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        if self.ws and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception:
                pass
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
        self.in_world = False
        self._fail_pending_skills("cancelled", "мост Minecraft остановлен")
        self._notify_abort("disconnect")

    async def _supervise_node(self, entry):
        node = shutil.which("node")
        if not node:
            log.warning("Minecraft: node.exe не найден в PATH — автозапуск клиента пропущен")
            return
        delay = 5
        while not self._stop.is_set():
            env = dict(os.environ)
            env["MC_CORE_URL"] = f"ws://127.0.0.1:{self.port}/ws"
            env["PUR_PARENT_PID"] = str(os.getpid())
            if config.MC_BOT_NAME:
                env["MC_BOT_NAME"] = config.MC_BOT_NAME
            if config.OWNER_MC:
                env["OWNER_MC"] = config.OWNER_MC
            if self.token:
                env["MC_BRIDGE_TOKEN"] = self.token
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    node, str(entry),
                    cwd=str(entry.parent.parent),
                    env=env,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                rc = await self._proc.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Minecraft-клиент не запустился: %s", e)
                rc = 1
            if self._stop.is_set():
                break
            if rc == 0:
                # 0 обычно значит, что уже запущен внешний run-mc.bat (pur2.pid)
                await asyncio.sleep(15)
                delay = 5
            else:
                log.warning("Minecraft-клиент завершился (код %s), перезапуск через %d с", rc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)

    def add_abort_callback(self, cb):
        if callable(cb) and cb not in self._abort_callbacks:
            self._abort_callbacks.append(cb)

    def _notify_abort(self, reason: str = "owner_stop"):
        for cb in list(self._abort_callbacks):
            try:
                cb(reason)
            except Exception:
                log.exception("Minecraft: ошибка в abort callback (%s)", reason)
        cog = getattr(self.mind, "cognition", None) if self.mind is not None else None
        planner = getattr(cog, "mc_planner", None) if cog is not None else None
        if planner is not None and hasattr(planner, "abort"):
            try:
                planner.abort(reason)
            except Exception:
                log.exception("Minecraft: ошибка при abort планировщика (%s)", reason)

    def _fail_pending_skills(self, status: str = "cancelled", summary: str = "навык прерван"):
        for sid, fut in list(self.pending_skills.items()):
            self.pending_skills.pop(sid, None)
            if not fut.done():
                fut.set_result({
                    "id": sid,
                    "ok": False,
                    "status": status,
                    "summary": summary,
                    "obs": dict(self.state or {}),
                })
        self.active_skill = None

    def log_milestone(self, text: str, significance: int = 1) -> bool:
        clean = str(text or "").strip()
        if not clean or not self.mind or not getattr(self.mind, "store", None):
            return False
        iid = self.mind.owner_instance()
        if not iid:
            return False
        try:
            self.mind.store.run(
                "INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,1)",
                iid, self._now(), "minecraft", clean[:300], max(1, min(3, int(significance))), "minecraft",
            )
            return True
        except Exception:
            log.exception("Minecraft: не удалось записать веху в events")
            return False

    def status_dict(self) -> dict:
        cog = getattr(self.mind, "cognition", None) if self.mind is not None else None
        planner = getattr(cog, "mc_planner", None) if cog is not None else None
        active_plan = None
        if planner is not None and hasattr(planner, "active_state"):
            try:
                active_plan = planner.active_state()
            except Exception:
                active_plan = None
        st = self.state if isinstance(self.state, dict) else {}
        return {
            "in_world": self.in_world,
            "world": self.world_name,
            "bot": self.bot_name,
            "connected": self.ws is not None and not self.ws.closed,
            "chat_enabled": self.is_chat_enabled(),
            "active_play": self.is_active_play(),
            "state": st,
            "active_skill": self.active_skill or st.get("active_skill"),
            "active_plan": active_plan,
            "events": self.last_events[-5:],
        }

    async def _handle_status(self, request):
        return web.json_response(self.status_dict())

    async def _handle_ws(self, request):
        if self.token:
            auth = request.headers.get("Authorization", "")
            qtok = request.query.get("token", "")
            if auth != f"Bearer {self.token}" and qtok != self.token:
                return web.Response(status=401, text="unauthorized")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        if self.ws and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception:
                pass
        self.ws = ws
        log.info("Minecraft-клиент подключился к мосту")
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        d = json.loads(msg.data)
                    except Exception:
                        continue
                    await self._on_packet(d)
                elif msg.type == WSMsgType.ERROR:
                    log.warning("WS ошибка: %s", ws.exception())
        finally:
            if self.ws is ws:
                self.ws = None
                self.in_world = False
                self.state = {}
                self._fail_pending_skills("cancelled", "соединение с Minecraft потеряно")
                self._notify_abort("disconnect")
            log.info("Minecraft-клиент отключился от моста")
        return ws

    def _now(self) -> float:
        return float(self.mind.now()) if self.mind is not None else time.monotonic()

    @staticmethod
    def _format_pos(pos) -> str:
        if isinstance(pos, (list, tuple)) and len(pos) >= 3:
            return f"({int(round(pos[0]))}, {int(round(pos[1]))}, {int(round(pos[2]))})"
        if isinstance(pos, dict) and all(k in pos for k in ("x", "y", "z")):
            return f"({int(round(pos['x']))}, {int(round(pos['y']))}, {int(round(pos['z']))})"
        return ""

    def _format_event(self, d: dict) -> str:
        kind = str(d.get("kind") or "").strip().lower()
        summary = str(d.get("summary") or "").strip()
        if summary:
            return summary[:240]
        pos_str = self._format_pos(d.get("pos"))
        if kind == "death":
            cause = str(d.get("cause") or "").strip()
            extra = f" ({cause})" if cause else ""
            where = f" на {pos_str}" if pos_str else ""
            return f"ты погибла{extra}{where}"
        if kind == "low_hp":
            hp = d.get("health", d.get("hp", "?"))
            return f"мало здоровья ({hp}/20), приходится отступать"
        if kind == "task_done":
            task = str(d.get("task") or d.get("cmd") or "задача").strip()
            item = str(d.get("item") or "").strip()
            cnt = d.get("count")
            tail = f" ({item}{f' x{cnt}' if cnt else ''})" if item else ""
            return f"задача выполнена: {task}{tail}"
        if kind == "task_failed":
            task = str(d.get("task") or d.get("cmd") or "задача").strip()
            reason = str(d.get("reason") or "не вышло").strip()
            return f"задача не удалась ({task}): {reason}"
        if kind == "owner_stop":
            return "хозяин остановил выполнение"
        if kind == "station_inspected":
            station = str(d.get("station") or "станцию").strip()
            return f"осмотрела {station}" + (f" на {pos_str}" if pos_str else "")
        return f"событие {kind}" + (f" {pos_str}" if pos_str else "")

    def _owner_mc_conv(self):
        if not self.mind:
            return None
        iid = self.mind.owner_instance()
        owner_id = self.mind.ident.owner_id()
        if config.OWNER_MC:
            uid = self.mind.ident.user_for("minecraft", config.OWNER_MC, config.OWNER_MC)
            chat_id = f"dm:{config.OWNER_MC}"
            chat = self.mind.ident.chat("minecraft", chat_id, "dm", "", uid)
            self.reply_mode.setdefault(chat_id, ("public", config.OWNER_MC))
            return chat["conv_id"]
        if iid and owner_id:
            row = self.mind.store.one(
                "SELECT id FROM convs WHERE instance_id=? AND kind='dm' AND user_id=?",
                iid, owner_id,
            )
            if row:
                return row["id"]
        row = self.mind.store.one("SELECT conv_id FROM chats WHERE platform='minecraft' ORDER BY id DESC LIMIT 1")
        return row["conv_id"] if row else None

    async def _speak_event(self, cid: int, summary: str):
        if not self.mind or self._handling_event:
            return
        self._handling_event = True
        try:
            sit = prompts.MC_EVENT.format(summary=summary)
            await self.mind.speak(cid, sit)
        except Exception:
            log.exception("Minecraft: ошибка при реакции на событие")
        finally:
            try:
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            finally:
                self._handling_event = False

    async def _on_event(self, d: dict):
        kind = str(d.get("kind") or "").strip().lower()
        if not kind:
            return
        if d.get("bot"):
            self.bot_name = str(d["bot"])
        if "world" in d and d.get("world"):
            self.world_name = str(d["world"])
        now = self._now()

        # Немедленные сигналы прерывания плана никогда не блокируются кулдауном событий
        if kind == "owner_stop":
            summary = self._format_event(d)
            self.last_events.append({"kind": kind, "summary": summary, "ts": now})
            if len(self.last_events) > 20:
                self.last_events = self.last_events[-20:]
            self._fail_pending_skills("cancelled", summary)
            self._notify_abort("owner_stop")
            return
        if kind == "death":
            self._fail_pending_skills("cancelled", "персонаж погиб")
            self._notify_abort("death")

        cd = EVENT_COOLDOWNS.get(kind, 20.0)
        prev = self._event_cd.get(kind)
        if prev is not None and (now - prev) < cd:
            return
        self._event_cd[kind] = now

        summary = self._format_event(d)
        self.last_events.append({"kind": kind, "summary": summary, "ts": now})
        if len(self.last_events) > 20:
            self.last_events = self.last_events[-20:]

        if kind not in IMPORTANT_EVENTS or not self.mind:
            return
        if not self.is_active_play():
            return
        iid = self.mind.owner_instance()
        if iid and kind in ("death", "task_done", "task_failed"):
            sig = 2 if kind == "death" else 1
            self.mind.store.run(
                "INSERT INTO events(instance_id, ts, kind, text, significance, source, told) VALUES(?,?,?,?,?,?,1)",
                iid, now, "minecraft", summary[:300], sig, "minecraft",
            )
        cid = self._owner_mc_conv()
        if cid and not self._handling_event:
            self.mind.spawn(self._speak_event(cid, summary))

    async def _on_skill_result(self, d: dict):
        sid = str(d.get("id") or "")
        obs = d.get("obs") if isinstance(d.get("obs"), dict) else {}
        if obs and any(k in obs for k in ("pos", "hp", "health", "food")):
            merged = dict(self.state or {})
            merged.update(obs)
            self.state = merged
        res = {
            "id": sid,
            "ok": bool(d.get("ok")),
            "status": str(d.get("status") or ("done" if d.get("ok") else "failed")),
            "summary": str(d.get("summary") or "")[:400],
            "obs": obs,
        }
        fut = self.pending_skills.pop(sid, None)
        if fut is not None and not fut.done():
            fut.set_result(res)
        if self.active_skill and self.active_skill.get("id") == sid:
            self.active_skill = None

    async def _on_packet(self, d: dict):
        t = d.get("type")
        if t in ("hello", "world_state"):
            was_in_world = self.in_world
            if d.get("bot"):
                self.bot_name = str(d["bot"])
            self.in_world = bool(d.get("in_world"))
            if "world" in d:
                self.world_name = str(d.get("world") or "")
            if isinstance(d.get("state"), dict):
                self.state = d["state"]
            elif not self.in_world:
                self.state = {}
            if was_in_world and not self.in_world:
                self._fail_pending_skills("cancelled", "бот вышел из мира")
                self._notify_abort("left_world")
            return
        if t == "skill_result":
            await self._on_skill_result(d)
            return
        if t == "event":
            await self._on_event(d)
            return
        if t != "chat":
            return
        player = str(d.get("player") or "").strip()
        text = str(d.get("text") or "").strip()
        if not player or not text or player.lower() == self.bot_name.lower():
            return
        if not self.is_active_play():
            log.info("Minecraft: чат от %s пропущен (не играет активно или mc.chat выключен)", player)
            return
        uid_ext = player.lower()
        dm = bool(d.get("dm"))
        players_count = int(d.get("players_count") or 1)
        if dm or (uid_ext == config.OWNER_MC and players_count <= 2):
            chat_kind = "dm"
            chat_id = f"dm:{uid_ext}"
            chat_title = ""
            self.reply_mode[chat_id] = ("dm" if dm else "public", player)
        else:
            chat_kind = "group"
            chat_id = f"world:{self.world_name or 'lan'}"
            chat_title = f"Minecraft ({self.world_name or 'мир'})"
            self.reply_mode[chat_id] = ("public", player)
        mentions = bool(d.get("mentions")) or (self.bot_name.lower() in text.lower())
        if self.on_message:
            inc = Incoming(
                platform="minecraft",
                chat_id=chat_id,
                chat_kind=chat_kind,
                chat_title=chat_title,
                user_id=uid_ext,
                user_name=player,
                text=text,
                msg_id=str(d.get("msg_id") or uuid.uuid4().hex[:8]),
                mentions_bot=mentions,
            )
            await self.on_message(inc)

    async def send(self, chat_id, text, reply_to=None) -> str | None:
        if not self.can_deliver(chat_id):
            raise RuntimeError("Minecraft: бот сейчас не в мире")
        parts = _split_chunks(text, 230)
        if not parts:
            return None
        default_mode = "dm" if str(chat_id).startswith("dm:") else "public"
        default_nick = str(chat_id).removeprefix("dm:")
        mode, nick = self.reply_mode.get(chat_id, (default_mode, default_nick))
        dm_to = nick if mode == "dm" else ""
        last_id = None
        for part in parts:
            last_id = uuid.uuid4().hex[:8]
            await self.ws.send_json({"type": "say", "text": part, "dm_to": dm_to, "id": last_id})
        return last_id

    async def _send_cancel_packet(self, skill_id: str = "") -> bool:
        if self.ws is None or self.ws.closed:
            return False
        try:
            await self.ws.send_json({"type": "cancel", "id": str(skill_id or "")})
            return True
        except Exception:
            return False

    async def send_skill(self, name: str, params: dict | None = None, timeout: float = 25.0) -> dict:
        if not self.can_deliver():
            return {
                "id": "",
                "ok": False,
                "status": "cancelled",
                "summary": "бот сейчас не в мире Minecraft",
                "obs": dict(self.state or {}),
            }
        skill_name = str(name or "").strip().lower()
        skill_id = uuid.uuid4().hex[:10]
        timeout_sec = max(0.05, min(120.0, float(timeout)))
        timeout_ms = int(round(timeout_sec * 1000))
        payload = {
            "type": "skill",
            "id": skill_id,
            "name": skill_name,
            "params": dict(params or {}),
            "timeout_ms": timeout_ms,
        }
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending_skills[skill_id] = fut
        self.active_skill = {
            "id": skill_id,
            "name": skill_name,
            "params": dict(params or {}),
            "started_ts": self._now(),
        }
        try:
            await self.ws.send_json(payload)
        except Exception as e:
            self.pending_skills.pop(skill_id, None)
            if self.active_skill and self.active_skill.get("id") == skill_id:
                self.active_skill = None
            log.warning("Minecraft: не удалось отправить навык %s: %s", skill_name, e)
            return {
                "id": skill_id,
                "ok": False,
                "status": "cancelled",
                "summary": f"ошибка отправки навыка: {e}",
                "obs": dict(self.state or {}),
            }
        try:
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        except asyncio.TimeoutError:
            await self._send_cancel_packet(skill_id)
            return {
                "id": skill_id,
                "ok": False,
                "status": "timeout",
                "summary": f"таймаут навыка {skill_name}",
                "obs": dict(self.state or {}),
            }
        except asyncio.CancelledError:
            await self._send_cancel_packet(skill_id)
            raise
        finally:
            self.pending_skills.pop(skill_id, None)
            if self.active_skill and self.active_skill.get("id") == skill_id:
                self.active_skill = None

    async def cancel_skill(self, skill_id: str | None = None) -> bool:
        target_id = str(skill_id or (self.active_skill["id"] if self.active_skill else ""))
        sent = await self._send_cancel_packet(target_id)
        cancelled_local = False
        if skill_id:
            fut = self.pending_skills.pop(skill_id, None)
            if fut is not None and not fut.done():
                fut.set_result({
                    "id": skill_id,
                    "ok": False,
                    "status": "cancelled",
                    "summary": "навык отменён",
                    "obs": dict(self.state or {}),
                })
                cancelled_local = True
            if self.active_skill and self.active_skill.get("id") == skill_id:
                self.active_skill = None
        else:
            if self.pending_skills or self.active_skill:
                cancelled_local = True
            self._fail_pending_skills("cancelled", "навык отменён")
        return bool(sent or cancelled_local)

    async def exec_action(self, action: dict) -> bool:
        if not self.can_deliver():
            return False
        cmd = str(action.get("cmd") or "").strip().lower()
        if cmd not in ALLOWED_CMDS:
            log.warning("Minecraft: неизвестная команда действия %r", cmd)
            return False
        if self._handling_event:
            log.info("Minecraft: пропуск авто-действия mc:%s внутри реакции на событие", cmd)
            return False
        payload = {"type": "command", "cmd": cmd}
        if action.get("radius") is not None:
            try:
                payload["radius"] = max(8, min(80, int(round(float(action["radius"])))))
            except (TypeError, ValueError):
                if cmd == "explore":
                    pass
        if cmd == "goto":
            try:
                payload["x"] = int(round(float(action["x"])))
                payload["y"] = int(round(float(action["y"])))
                payload["z"] = int(round(float(action["z"])))
            except (KeyError, TypeError, ValueError):
                return False
        else:
            for coord in ("x", "y", "z"):
                if action.get(coord) is not None:
                    try:
                        payload[coord] = int(round(float(action[coord])))
                    except (TypeError, ValueError):
                        pass
        if action.get("count") is not None:
            try:
                payload["count"] = max(1, min(512, int(round(float(action["count"])))))
            except (TypeError, ValueError):
                pass
        for key, max_len in (("item", 80), ("target", 80), ("place", 60), ("structure", 60)):
            val = action.get(key)
            if val is not None:
                s = str(val).strip()[:max_len]
                if s:
                    payload[key] = s

        if cmd in ("gather", "make", "smelt", "give", "withdraw") and "item" not in payload:
            if "target" in payload:
                payload["item"] = payload["target"]
            else:
                return False
        if cmd in ("set_place", "go_place") and "place" not in payload:
            fallback = payload.get("target") or payload.get("item")
            if fallback:
                payload["place"] = fallback[:60]
            else:
                return False
        if cmd == "build" and "structure" not in payload:
            fallback = payload.get("item") or payload.get("target")
            if fallback:
                payload["structure"] = fallback[:60]
            else:
                return False

        try:
            await self.ws.send_json(payload)
            return True
        except Exception as e:
            log.warning("Minecraft: не удалось отправить команду %s: %s", cmd, e)
            return False

    def describe_status(self) -> str:
        st = self.state or {}
        if not st:
            return ""
        bits = []
        hp = st.get("health", st.get("hp"))
        if hp is not None:
            bits.append(f"здоровье {hp}/20")
        if st.get("food") is not None:
            bits.append(f"сытость {st['food']}/20")
        pos_str = self._format_pos(st.get("pos"))
        if pos_str:
            bits.append(f"координаты {pos_str}")
        dim_raw = str(st.get("dimension") or st.get("dim") or "").strip()
        if dim_raw:
            dim_ru = DIM_RU.get(dim_raw.lower(), dim_raw)
            if dim_ru != "верхний мир" or "dimension" in st:
                bits.append(f"мир: {dim_ru}")
        if st.get("time"):
            bits.append(str(st["time"]))
        elif "isNight" in st:
            bits.append("ночь" if st.get("isNight") else "день")
        weather_raw = str(st.get("weather") or "").strip()
        if weather_raw and weather_raw.lower() not in ("clear", "ясно"):
            bits.append(WEATHER_RU.get(weather_raw.lower(), weather_raw))
        mode_raw = str(st.get("mode") or "").strip().lower()
        if mode_raw and mode_raw != "free":
            bits.append(f"режим: {MODE_RU.get(mode_raw, mode_raw)}")
        task = st.get("task")
        if isinstance(task, dict) and (task.get("name") or task.get("detail")):
            t_name = str(task.get("name") or "").strip()
            t_det = str(task.get("detail") or "").strip()
            bits.append(f"задача: {t_name}" + (f" ({t_det})" if t_det and t_det != t_name else ""))
        elif isinstance(task, str) and task.strip():
            bits.append(f"задача: {task.strip()}")
        elif st.get("activity"):
            bits.append(f"сейчас {st['activity']}")

        eq = st.get("equipped")
        if isinstance(eq, dict):
            eq_parts = []
            if eq.get("hand"):
                eq_parts.append(f"в руке {eq['hand']}")
            if eq.get("offhand"):
                eq_parts.append(f"вторая рука {eq['offhand']}")
            armor = eq.get("armor")
            if isinstance(armor, list) and armor:
                eq_parts.append("броня: " + ", ".join(str(a) for a in armor if a))
            elif isinstance(armor, str) and armor:
                eq_parts.append(f"броня: {armor}")
            if eq_parts:
                bits.append("экипировка (" + "; ".join(eq_parts) + ")")
        elif isinstance(eq, list) and eq:
            bits.append("экипировка: " + ", ".join(str(x) for x in eq[:6]))
        elif isinstance(eq, str) and eq.strip():
            bits.append(f"экипировка: {eq.strip()}")

        inv = st.get("inventory")
        if isinstance(inv, list) and inv:
            inv_items = []
            for it in inv[:10]:
                if isinstance(it, dict) and it.get("name"):
                    cnt = it.get("count", 1)
                    inv_items.append(f"{it['name']} x{cnt}" if cnt and cnt != 1 else str(it["name"]))
                elif it:
                    inv_items.append(str(it))
            if inv_items:
                bits.append("инвентарь: " + ", ".join(inv_items))
        elif isinstance(inv, dict) and inv:
            inv_items = [f"{k} x{v}" if v != 1 else str(k) for k, v in list(inv.items())[:10] if v]
            if inv_items:
                bits.append("инвентарь: " + ", ".join(inv_items))

        threats = st.get("threats")
        if isinstance(threats, list) and threats:
            bits.append("угрозы: " + ", ".join(str(x) for x in threats[:5]))
        if st.get("nearby"):
            bits.append("рядом: " + ", ".join(str(x) for x in st["nearby"][:6]))
        places = st.get("places")
        if isinstance(places, list) and places:
            p_names = [str(p.get("name") if isinstance(p, dict) else p) for p in places[:8] if p]
            if p_names:
                bits.append("места: " + ", ".join(p_names))
        rec = st.get("recoverableDeath")
        if rec:
            rec_pos = self._format_pos(rec.get("pos") if isinstance(rec, dict) else None)
            bits.append("можно вернуть вещи со смерти" + (f" {rec_pos}" if rec_pos else ""))
        return "; ".join(bits)

    def prompt_block(self) -> str:
        if not self.is_active_play():
            return ""
        world = f" («{self.world_name}»)" if self.world_name else ""
        return prompts.MC_RULES.format(world=world, state=self.describe_status() or "в игре")
