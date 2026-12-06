"""Чек-лист запуска (с 8 ноября): после старта ядро проверяет свои системы и пишет одной строкой «запуск завершён».

    ✓ — работает; ⚠ — работает не всё или выключено настройкой (она живёт и без этого); ✗ — сломано.

Итог попадает в лог (и в консоль), в mind.startup — для пульта (вкладка «Она»).
Модель chat проверяется коротким запросом (несколько токенов); выключить: STARTUP_PING=0.
"""
import asyncio
import logging
import time

from . import config
from .cognition.contracts import is_agi_enabled

log = logging.getLogger("start")
OK, WARN, BAD = "ok", "warn", "bad"
MARK = {OK: "✓", WARN: "⚠", BAD: "✗"}
_TOGGLE_LABELS = (
    ("agi.bg_thoughts", "мысли"),
    ("agi.goals", "цели"),
    ("agi.embeddings", "векторы"),
    ("agi.metacog", "метакогниция"),
    ("agi.mc_autonomy", "mc"),
)


def platform_ready(p):
    if hasattr(p, "ready") and hasattr(p.ready, "is_set"):
        return p.ready.is_set()
    if hasattr(p, "bot_id"):
        return bool(p.bot_id)
    return True


async def wait_platforms(mind, timeout):
    t_end = time.monotonic() + timeout
    while time.monotonic() < t_end:
        if all(platform_ready(p) for p in mind.platforms.values()):
            return
        await asyncio.sleep(0.5)


async def ping_chat(mind):
    """(статус, текст) по модели chat: короткий запрос — ключ, адрес и модель живы."""
    chain = mind.llm.chain("chat")
    if not chain:
        return BAD, "цепочка моделей пуста"
    name = chain[0][0]
    if config.env("STARTUP_PING", "1") == "0":
        return OK, f"{name} (без проверки, STARTUP_PING=0)"
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(mind.llm.chat("chat", [{"role": "user", "content": "Ответь одним словом: ок"}],
                                             max_tokens=8, temperature=0), 45)
    except Exception as e:
        return BAD, f"{name}: не отвечает — {str(e)[:160]}"
    took = time.monotonic() - t0
    return (OK if took < 15 else WARN), f"{name}: ответила за {took:.1f} с"


async def check(mind, panel=None, tunnel=None, started=None, platform_wait=40):
    """Проверить системы и записать итог. Возвращает список пунктов {status, name, text}."""
    started = started or time.time()
    await wait_platforms(mind, platform_wait)
    items = []

    def add(status, name, text):
        items.append({"status": status, "name": name, "text": text})

    # база
    try:
        n = mind.store.val("SELECT MAX(n) FROM schema_version") or 0
        add(OK, "база", f"{config.DB_PATH.name}, миграций {n}")
    except Exception as e:
        add(BAD, "база", str(e)[:160])
    # персонаж и мир
    add(OK, "персонаж", f"{mind.char.name}, мир {config.WORLD}")
    # модели
    status, text = await ping_chat(mind)
    add(status, "модель chat", text)
    smart = mind.llm.chain("smart")
    add(OK if smart else BAD, "модель smart", smart[0][0] if smart else "цепочка пуста")
    # платформы
    if not mind.platforms:
        add(BAD, "платформы", "ни одной — заполни TG_TOKEN и/или DISCORD_TOKEN")
    for name, p in mind.platforms.items():
        if name == "minecraft":
            if not platform_ready(p):
                add(BAD, name, f"мост не поднялся за {platform_wait} с")
            elif getattr(p, "in_world", False):
                wname = f" «{p.world_name}»" if getattr(p, "world_name", "") else ""
                add(OK, name, f"мост 127.0.0.1:{p.port}, в мире{wname} как {p.bot_name}")
            else:
                add(OK, name, f"мост 127.0.0.1:{p.port}, ждёт LAN-мир")
            continue
        allowed = {"telegram": config.TG_ALLOWED, "discord": config.DISCORD_ALLOWED}.get(name)
        who = getattr(p, "username", "") or (str(p.client.user) if hasattr(p, "client") and getattr(p.client, "user", None) else "")
        if not platform_ready(p):
            add(BAD, name, f"не подключился за {platform_wait} с")
        elif allowed is not None and not allowed:
            add(WARN, name, f"на связи{' как ' + who if who else ''}, но список разрешённых пуст — в личку пишет кто угодно")
        else:
            add(OK, name, f"на связи{' как ' + who if who else ''}")
    # пульт
    if not config.PANEL:
        add(WARN, "пульт", "выключен (PANEL=0)")
    elif panel is None:
        add(BAD, "пульт", f"не запустился (порт {config.PANEL_PORT} занят?)")
    else:
        where = f"http://127.0.0.1:{config.PANEL_PORT}"
        if tunnel is not None:
            where += f", снаружи: {tunnel.url}" if getattr(tunnel, "url", "") else ", туннель ещё поднимается"
        add(OK, "пульт", where)
    # шахматы
    chess = getattr(mind, "chess", None)
    if not config.LICHESS_TOKEN:
        add(WARN, "шахматы", "выключены: нет LICHESS_TOKEN")
    elif chess is not None and chess.ready:
        add(OK, "шахматы", f"Lichess как {chess.my_name}, реплики во время партии — в {'чат партии' if chess.in_lichess_chat else 'личку'}")
    else:
        add(BAD, "шахматы", getattr(chess, "why", "") or "не запустились")
    # tricky towers
    tr = getattr(mind, "tricky", None)
    if tr is not None:
        if tr.online:
            add(OK, "tricky towers", f"PurBridge {tr.version or '?'} ({tr.url})")
        else:
            add(WARN, "tricky towers", f"игра пока не запущена ({tr.url})")
    # зрение и слух
    try:
        from .senses import ffmpeg_path
        ff = ffmpeg_path()
        add(OK if ff else WARN, "ffmpeg", "найден" if ff else "не найден — видео и голосовые хуже (setup.bat скачает)")
    except Exception as e:
        add(WARN, "ffmpeg", str(e)[:120])
    # жизнь и погода
    sim = getattr(mind, "sim", None)
    if sim is None:
        add(WARN, "жизнь", "симуляция выключена")
    else:
        iid = mind.owner_instance()
        if iid:
            try:
                sim.step(iid)
                s = sim.snapshot(iid)
                add(OK, "жизнь", f"{s.get('act_name', '?')} · {s.get('place_name', '?')} · заряд {round(sim.get(iid)['charge'])}%")
            except Exception as e:
                add(BAD, "жизнь", str(e)[:160])
        else:
            add(OK, "жизнь", "копия жизни появится с первым сообщением")
        w = getattr(sim, "weather", None)
        if w is not None:
            if getattr(w, "offline", False):
                add(WARN, "погода", "без сети (WEATHER=0) — климат месяца")
            else:
                try:
                    await asyncio.wait_for(w.refresh(), 20)
                except Exception:
                    pass
                add(OK if w.fetched else WARN, "погода", "Open-Meteo" if w.fetched else "Open-Meteo не ответил — климат месяца")
    # разум и гибридная память
    rec = getattr(mind, "recall", None)
    if rec is not None and callable(getattr(rec, "diagnostics", None)):
        try:
            diag = rec.diagnostics(mind.owner_instance() or 0)
            lex = "FTS5" if diag.get("fts_enabled") else "LIKE"
            emb_m = diag.get("embed_model") or ""
            rec_txt = f"{lex} + {emb_m}" if emb_m else lex
        except Exception:
            rec_txt = "FTS5"
    else:
        rec_txt = "нет"
    cog = getattr(mind, "cognition", None)
    if cog is None:
        add(WARN, "Разум", f"выключен · память: {rec_txt}")
    elif not is_agi_enabled(mind.store):
        add(WARN, "Разум", f"выключен (AGI_ENABLED=0) · память: {rec_txt}")
    else:
        active = [lbl for key, lbl in _TOGGLE_LABELS if is_agi_enabled(mind.store, key)]
        t_str = ", ".join(active) if active else "все модули выкл"
        add(OK if active else WARN, "Разум", f"{t_str} · память: {rec_txt}")

    took = time.time() - started
    counts = {k: sum(1 for x in items if x["status"] == k) for k in (OK, WARN, BAD)}
    head = (f"Запуск завершён за {took:.0f} с: {MARK[OK]} {counts[OK]}"
            + (f", {MARK[WARN]} {counts[WARN]}" if counts[WARN] else "")
            + (f", {MARK[BAD]} {counts[BAD]}" if counts[BAD] else ""))
    lines = [head] + [f"  {MARK[x['status']]} {x['name']}: {x['text']}" for x in items]
    (log.warning if counts[BAD] else log.info)("\n".join(lines))
    mind.startup = {"ts": time.time(), "took": round(took, 1), "items": items, "head": head}
    return items
