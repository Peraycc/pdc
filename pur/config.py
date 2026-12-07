"""Настройки из файла .env в корне проекта. Секреты живут только там."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env(path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(ROOT / ".env")


def env(name, default=""):
    return os.environ.get(name, default).strip()


def env_list(name):
    return [x.strip() for x in env(name).split(",") if x.strip()]


def env_float(name, default):
    try:
        return float(env(name) or default)
    except ValueError:
        return float(default)


def env_int(name, default):
    try:
        raw = env(name)
        return int(raw) if raw != "" else int(default)
    except ValueError:
        return int(default)


# --- персонаж и мир ---
WORLD = env("WORLD", "pur01")
WORLD_DIR = ROOT / "worlds" / WORLD
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / f"{WORLD}.db"
LOG_DIR = ROOT / "logs"
TZ = env("TZ_NAME", "Europe/Moscow")
FAST = env("FAST_MODE", "0") == "1"
WEATHER = env("WEATHER", "1") == "1"   # 0 — не ходить в Open-Meteo, климат месяца  # без человеческих пауз и сна — для отладки

# --- Telegram ---
TG_TOKEN = env("TG_TOKEN")
TG_ALLOWED = set(env_list("TG_ALLOWED_IDS") or env_list("ALLOWED_IDS"))
TG_ADMINS = set(env_list("TG_ADMIN_IDS") or env_list("ADMIN_IDS")) or set(TG_ALLOWED)
TG_PROXY = env("TG_PROXY")  # если api.telegram.org не открывается: http://127.0.0.1:порт или socks5://…

# --- Discord ---
DISCORD_TOKEN = env("DISCORD_TOKEN")
DISCORD_ALLOWED = set(env_list("DISCORD_ALLOWED_IDS"))
DISCORD_ADMINS = set(env_list("DISCORD_ADMIN_IDS")) or set(DISCORD_ALLOWED)

# --- кто ты: аккаунты владельца на разных платформах — это один человек и одна её жизнь ---
OWNER_TG = env("OWNER_TG") or (sorted(TG_ADMINS)[0] if TG_ADMINS else "")
OWNER_DISCORD = env("OWNER_DISCORD") or (sorted(DISCORD_ADMINS)[0] if DISCORD_ADMINS else "")

# --- модели (см. llm.py) ---
LLM_BASE_URL = env("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
LLM_API_KEY = env("LLM_API_KEY")
LLM_MODEL = env("LLM_MODEL", "deepseek-chat")
MODEL_EMBED = env("MODEL_EMBED", "")
TIMEOUT_EMBED = env_int("TIMEOUT_EMBED", 20)
EMBED_DIM = env_int("EMBED_DIM", 0)

# --- когнитивная архитектура («Разум Пур») ---
AGI_ENABLED = env("AGI_ENABLED", "1") == "1"
AGI_THOUGHT_MIN = env_int("AGI_THOUGHT_MIN", 30)
AGI_GOAL_MIN = env_int("AGI_GOAL_MIN", 180)
AGI_MAX_THOUGHTS_HOUR = env_int("AGI_MAX_THOUGHTS_HOUR", 3)
AGI_MAX_SEARCH_DAY = env_int("AGI_MAX_SEARCH_DAY", 2)
AGI_MC_MAX_STEPS = env_int("AGI_MC_MAX_STEPS", 6)
AGI_STUDY_MIN = env_int("AGI_STUDY_MIN", 120)
AGI_MAX_STUDY_DAY = env_int("AGI_MAX_STUDY_DAY", 3)
AGI_CREATIVE_MIN = env_int("AGI_CREATIVE_MIN", 240)
AGI_MAX_CREATIVE_DAY = env_int("AGI_MAX_CREATIVE_DAY", 2)
AGI_CHAPTER_DAYS = env_int("AGI_CHAPTER_DAYS", 7)
AGI_SANDBOX_ENABLED = env("AGI_SANDBOX_ENABLED", "1") == "1"
AGI_AUTO_BUDGET = env("AGI_AUTO_BUDGET", "1") == "1"
AGI_VAULT_DIR = env("AGI_VAULT_DIR", "data/vault")
AGI_MAX_RESEARCH_DAY = env_int("AGI_MAX_RESEARCH_DAY", 2)
AGI_RESEARCH_HOPS = env_int("AGI_RESEARCH_HOPS", 3)
AGI_SYSTEM2_ENABLED = env_int("AGI_SYSTEM2_ENABLED", 1)

# --- зрение рабочего стола (Desktop Vision — по умолчанию ВЫКЛЮЧЕНО ради приватности) ---
DESKTOP_VISION = env_int("DESKTOP_VISION", 0)
DESKTOP_AUTO_SEC = env_int("DESKTOP_AUTO_SEC", 0)
DESKTOP_WINDOW_ONLY = env_int("DESKTOP_WINDOW_ONLY", 0)
DESKTOP_BLOCKLIST = env("DESKTOP_BLOCKLIST", "")

# --- пульт (мини-приложение в Telegram) ---
PANEL = env("PANEL", "1") == "1"
PANEL_PORT = int(env("PANEL_PORT", "8787") or 8787)
PANEL_URL = env("PANEL_URL")            # свой постоянный адрес; пусто = Cloudflare Quick Tunnel
# Пульт в Telegram (снаружи, через туннель): пока выключен — провайдер режет Cloudflare. 1 = включить снова
PANEL_TG = env("PANEL_TG", "0") == "1" or bool(PANEL_URL)
CLOUDFLARED = env("CLOUDFLARED_PATH")   # пусто = tools\cloudflared.exe или из PATH

# --- шахматы и прочее (этап M6) ---
LICHESS_TOKEN = env("LICHESS_TOKEN")
CHESS_CHAT = env("CHESS_CHAT", "lichess").lower()   # где её реплики во время партии: lichess (чат партии) или telegram
STOCKFISH_PATH = env("STOCKFISH_PATH")
FFMPEG_PATH = env("FFMPEG_PATH")

# --- Minecraft (клиент в папке minecraft/) ---
MINECRAFT = env("MINECRAFT", "0") == "1"
MC_PORT = int(env("MC_PORT", "8788") or 8788)
MC_AUTOSTART = env("MC_AUTOSTART", "1") == "1"
MC_CHAT = env("MC_CHAT", "1") == "1"  # 0 — не отправлять чат/события Minecraft в разум Пур
MC_BOT_NAME = env("MC_BOT_NAME", "Pur")
MC_TOKEN = env("MC_BRIDGE_TOKEN")
MC_ALLOWED = {x.lower() for x in env_list("MC_ALLOWED_NAMES")}
MC_ADMINS = {x.lower() for x in env_list("MC_ADMIN_NAMES")} or set(MC_ALLOWED)
OWNER_MC = env("OWNER_MC").lower() or (sorted(MC_ADMINS)[0] if MC_ADMINS else "")

# --- Tricky Towers (плагин PurBridge на 127.0.0.1:7777, исходники в tricky_towers/) ---
TRICKY = env("TRICKY_TOWERS", "0") == "1"
TRICKY_URL = env("TRICKY_URL", "http://127.0.0.1:7777").rstrip("/")
TRICKY_GAME_DIR = env("TRICKY_GAME_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\Tricky Towers")
