"""Сборка ядра: часы, хранилище, мир, модели, платформы, разум, жизнь."""
import asyncio
import logging
import logging.handlers
import sys
import time

from . import config
from .character import World
from .chess import Chess
from .clock import Clock, FakeClock
from .cognition import CognitiveEngine, McGoalExecutor
from .commands import Commands
from .desktop import DesktopVision
from .identity import Identity
from .initiative import Initiative
from .life import Life
from .llm import Gateway
from .memory import Keeper
from .mind import Mind
from .recall import Recall
from .search import Search
from .senses import Senses
from .sim.color import Colorist
from .sim.engine import LifeSim
from .sim.weather import Weather
from .store import Store
from .tricky import TrickyTowers

log = logging.getLogger("app")


class Restart(Exception):
    """Платформа не подключилась — выходим, run.bat перезапустит."""


class ShortReconnect(logging.Filter):
    """Discord при обрыве сети пишет на каждую попытку переподключения простыню трейсбэка — оставляем одну строку."""

    def filter(self, record):
        if record.name == "asyncio" and record.exc_info and isinstance(record.exc_info[1], ConnectionAbortedError):
            if "_ProactorBasePipeTransport" in str(record.msg) or "10053" in str(record.exc_info[1]):
                return False
        if record.name.startswith("discord") and record.exc_info and "reconnect" in str(record.msg).lower():
            exc = record.exc_info[1]
            cause = getattr(exc, "__cause__", None) or exc
            record.msg = f"{record.getMessage()} — нет связи с Discord: {type(cause).__name__}: {str(cause)[:120]}"
            record.args, record.exc_info, record.exc_text = (), None, None
        return True


def setup_logging():
    config.LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(name)s: %(message)s", "%d.%m %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(config.LOG_DIR / "pur.log", maxBytes=5_000_000,
                                              backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    for h in root.handlers:
        h.addFilter(ShortReconnect())
    for noisy in ("httpx", "discord", "discord.gateway", "discord.http"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # Голосовая поддержка теперь включена (M7), убираем предупреждение
    logging.getLogger("discord.client").setLevel(logging.WARNING)


def make_sim(mind, offline=False, rng=None):
    """Жизнь (M2): мир, погода по координатам, базовое настроение — от её отношения к владельцу копии."""
    loc = mind.world["world"].get("location") or {}
    weather = Weather(mind.store, mind.clock, float(loc.get("lat", 55.55)), float(loc.get("lon", 37.55)),
                      offline=offline or not config.WEATHER)

    def bond_of(iid):
        owner = mind.store.val("SELECT owner_id FROM instances WHERE id=?", iid)
        row = mind.store.one("SELECT bond FROM relations WHERE instance_id=? AND user_id=?", iid, owner)
        return float(row["bond"]) if row else mind.char.bond_start

    return LifeSim(mind.world, mind.store, mind.clock, weather, rng=rng, bond_of=bond_of)


def build(platforms=None, clock=None, store=None, llm=None, search=None, rng=None):
    clock = clock or Clock(config.TZ)
    store = store or Store(config.DB_PATH)
    world = World(config.WORLD_DIR)
    llm = llm or Gateway(store, clock)
    ident = Identity(store, clock)
    if platforms is None:
        platforms = {}
        if config.TG_TOKEN:
            from .platforms.telegram import TelegramPlatform
            platforms["telegram"] = TelegramPlatform(config.TG_TOKEN, config.TG_PROXY)
        if config.DISCORD_TOKEN:
            from .platforms.discord_adapter import DiscordPlatform
            platforms["discord"] = DiscordPlatform(config.DISCORD_TOKEN)
        if config.MINECRAFT:
            from .platforms.minecraft import MinecraftPlatform
            platforms["minecraft"] = MinecraftPlatform()
    mind = Mind(store, clock, world, llm, ident, platforms, search if search is not None else Search(store=store, clock=clock))
    mind.memory = Keeper(mind)
    mind.recall = Recall(store, llm=llm, clock=clock)
    mind.sim = make_sim(mind, offline=isinstance(clock, FakeClock), rng=rng)
    mind.colorist = Colorist(mind, mind.sim)
    mind.initiative = Initiative(mind)
    mind.senses = Senses(mind)
    mind.chess = Chess(mind)  # заработает после start() — в main(), когда есть LICHESS_TOKEN и Stockfish
    mind.tricky = TrickyTowers(mind) if config.TRICKY else None
    cognition = CognitiveEngine(mind)
    if cognition.mc_planner is None and McGoalExecutor is not None:
        cognition.mc_planner = McGoalExecutor(
            mind,
            workspace=cognition.workspace,
            beliefs=cognition.beliefs,
            metacog=cognition.metacog,
        )
    mind.cognition = cognition
    mind.desktop = DesktopVision(
        store,
        clock,
        llm=llm,
        workspace=cognition.workspace if cognition else None,
    )
    if mind.sim:
        mind.sim.add_event_listener(cognition.on_sim_event)
        mind.sim.add_activity_listener(cognition.on_activity_done)
    mind.commands = Commands(mind)
    for p in platforms.values():
        p.on_message = mind.on_incoming
        # Для Discord платформы устанавливаем ссылку на mind для голосовых каналов
        if hasattr(p, 'mind'):
            p.mind = mind
    return mind, Life(mind)


async def start_panel(mind):
    """Пульт на 127.0.0.1 и туннель наружу; новый адрес — в кнопку «Пульт» у админов в Telegram."""
    from .panel.server import Panel
    from .panel.tunnel import Tunnel
    panel = Panel(mind)
    try:
        await panel.start()
    except OSError as e:
        log.error("пульт не запустился (порт %d занят?): %s", config.PANEL_PORT, e)
        return None, None
    mind.panel = panel

    async def on_url(url):
        panel.url = url
        mind.store.set_setting("panel.url", url)
        tg = mind.platforms.get("telegram")
        if not tg:
            return
        for admin in config.TG_ADMINS:
            for attempt in range(3):
                try:
                    await tg.set_menu_button(admin, url + "/")
                    log.info("кнопка «Пульт» обновлена для %s", admin)
                    break
                except Exception as e:
                    log.warning("кнопка «Пульт» для %s: %s", admin, e)
                    await asyncio.sleep(10 * (attempt + 1))

    if not config.PANEL_TG:  # пульт только на этом ПК; старую кнопку «Пульт» в Telegram убираем
        tg = mind.platforms.get("telegram")
        for admin in config.TG_ADMINS if tg else []:
            try:
                await tg.set_menu_button(admin, "")
            except Exception as e:
                log.warning("кнопка меню для %s: %s", admin, e)
        log.info("пульт в Telegram выключен (PANEL_TG=0) — только на этом ПК: http://127.0.0.1:%d", config.PANEL_PORT)
        return panel, None
    return panel, Tunnel(config.PANEL_PORT, on_url)


async def main():
    started = time.time()
    setup_logging()
    if not config.LLM_API_KEY:
        log.error("Заполни LLM_API_KEY в файле .env")
        raise SystemExit(2)
    mind, life = build()
    if not mind.platforms:
        log.error("Нет ни одной платформы: заполни TG_TOKEN и/или DISCORD_TOKEN в .env")
        raise SystemExit(2)
    for name, allowed in (("telegram", config.TG_ALLOWED), ("discord", config.DISCORD_ALLOWED), ("minecraft", config.MC_ALLOWED)):
        if name in mind.platforms and not allowed:
            log.warning("%s: список разрешённых пуст — в личку ей может писать кто угодно", name)
    log.info("PUR v2 (M1–M7): %s, мир %s, платформы: %s, модель chat: %s%s", mind.char.name, config.WORLD,
             ", ".join(mind.platforms), mind.llm.chain("chat")[0][0], " · FAST_MODE" if config.FAST else "")
    async def run_platform(name, p):
        try:
            await p.start()
        except Exception as e:
            if "401" in str(e) or "Unauthorized" in str(e):
                log.error("%s: токен не подошёл (%s) — проверь .env; остальные платформы работают", name, e)
                return
            # нет сети при старте и т.п. — выходим, run.bat перезапустит через 15 с
            log.error("%s не подключился: %s — перезапуск", name, str(e) or type(e).__name__)
            raise Restart(name)

    tasks = [asyncio.create_task(run_platform(n, p), name=n) for n, p in mind.platforms.items()]
    tasks.append(asyncio.create_task(life.run(), name="life"))
    if config.LICHESS_TOKEN:
        await mind.chess.start()
    if mind.tricky:
        await mind.tricky.start()
    panel = tunnel = None
    if config.PANEL:
        panel, tunnel = await start_panel(mind)
        if tunnel:
            tasks.append(asyncio.create_task(tunnel.run(), name="tunnel"))

    async def checklist():  # строчка «запуск завершён» и проверка систем — когда платформы подключатся
        try:
            from . import startup
            await startup.check(mind, panel, tunnel, started)
        except Exception:
            log.exception("чек-лист запуска не удался")
    mind.spawn(checklist())
    try:
        await asyncio.gather(*tasks)
    finally:
        if tunnel:
            await tunnel.stop()
        if panel:
            await panel.stop()
        for p in mind.platforms.values():
            try:
                await p.stop()
            except Exception:
                pass
        await mind.chess.stop()
        if mind.tricky:
            await mind.tricky.stop()
        await mind.llm.close()
        mind.store.close()
