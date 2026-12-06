"""Шахматы на Lichess — одно из её занятий (перенесено из v1 и встроено в жизнь).

Она играет через бот-аккаунт с любым, кто сказал ей свой ник (или кинул ссылку на профиль).
Ходы выбирает Stockfish с ограниченной силой, характер и реплики — языковая модель.
Сила подстраивается под игрока: при знакомстве она заметно сильнее, потом — чуть сильнее него.
О каждом игроке она помнит шахматный портрет: стиль, частые ошибки, дебюты, яркие ходы.

Встроено в жизнь:
- партия — занятие «chess» в симуляции: на время партии остальные дела ждут;
- спит или нет связи — вызов отклоняется («позже»), как у человека;
- итог партии — событие в журнале и тепло в отношении; после партии она пишет ему сама;
- она сама может бросить вызов (действие chess) и иногда предложить сыграть (инициатива).

Нужно: LICHESS_TOKEN бот-аккаунта и Stockfish (STOCKFISH_PATH или tools/stockfish.exe).
Перевести аккаунт в бота (один раз, необратимо): python -m pur.chess --upgrade
"""
import asyncio
import json
import logging
import random
import re
import shutil
import sys
from pathlib import Path

import httpx

from . import config

try:
    import chess
    import chess.engine
except ImportError:  # без python-chess шахматы просто выключены
    chess = None

log = logging.getLogger("chess")
API = "https://lichess.org"
MAX_GAMES = 1             # одна партия за раз: она же одна
CHALLENGE_WAIT = 10 * 60  # сколько ждать, пока примут её вызов
NICK_RE = re.compile(r"lichess\.org/@/([A-Za-z0-9_-]{2,30})", re.I)
LINK_RE = re.compile(r"(?:https?://)?(?:www\.)?lichess\.org/[^\s)>\]»\"']*", re.I)
CHESS_WORDS = re.compile(r"шахм|партию|партия|личесс|lichess|реванш|блиц|рапид|дебют|\bгг\b", re.I)
MENTION_CHANCE = 0.12     # как часто портрет попадает в обычный разговор

# --- реакции на ходы в переписке (редко; множится на её разговорчивость от отношения) ---
REACT_GAP_PLY = 8         # не чаще, чем раз в 4 хода
REACT_GAP_SEC = 60
REACT_CHANCE = {"start": 0.35, "blunder": 0.45, "great": 0.3, "own_exploited": 0.45, "own_fixed": 0.35,
                "time_trouble": 0.15, "quiet": 0.025}

# --- время на ход и премувы ---
LONG_THINK = 0.06
PREMOVE_RECAPTURE = 0.3
PREMOVE_TIME_TROUBLE = 0.3
PREMOVE_OTHER = 0.04

# --- подстройка силы ---
DEFAULT_EST = 1200
INTRO_GAMES = 3
INTRO_EDGE = 350
NORMAL_EDGE = 80

AFTER_GAME = """Вы с ним только что доиграли партию в шахматы на Lichess: {result}. Ходов: {moves}. Дебют: {opening}. {highlights}Общий счёт ваших партий (ты–он): {score}.
{snapshot}
Напиши ему об этом — коротко и по-своему: порадуйся, подколи, вспомни яркий момент, предложи реванш, если хочется."""

PORTRAIT = """Ты — шахматная память персонажа по имени {name}. Обнови её впечатление об игре соперника {player}.

ПРЕЖНИЙ ПОРТРЕТ:
{old}

ТОЛЬКО ЧТО СЫГРАННАЯ ПАРТИЯ:
{game}

Напиши новый портрет — 2–4 коротких предложения от лица {name}: стиль игры (атакует, осторожничает, торопится…), типичные ошибки, любимые дебюты, запомнившиеся ходы. Опирайся на все партии, а не только на последнюю. Только текст портрета."""

MOVE_REACT = """Вы с ним прямо сейчас играете в шахматы на Lichess.
{snapshot}
Что произошло: {event}.
Можешь написать ему короткую реакцию — как человек, который между ходами строчит в чат: одно короткое сообщение, без разбора позиции, шахматную запись ходов — только если это звучит естественно. Чаще всего в такой момент молчат — если писать незачем, decision: silent."""
REACT_STYLE = ("micro", 1, "Сейчас ответь совсем коротко: 1–5 слов.")
IN_GAME_CHAT = ("Ты пишешь не в мессенджер, а в чат самой партии на Lichess, прямо рядом с доской: "
                "одна короткая строчка, без ссылок и без реакций-эмодзи.")
CHAT_REPLY = """Вы с ним прямо сейчас играете в шахматы на Lichess.
{snapshot}
Он написал тебе в чате партии: «{text}».
Ответь там же, одной короткой строчкой (как в игровом чате) — или промолчи (decision: silent), если отвечать незачем."""
CHAT_MAX = 140             # длина строки в чате партии на Lichess
CHAT_GAP = 4               # не чаще раза в N секунд
CHAT_TAG = "[в чате партии на Lichess] "

NO_NICK = "Ты хотела бросить вызов на Lichess, но не знаешь его ник там. Спроси ник или ссылку на профиль."
BAD_NICK = "Ты попробовала найти на Lichess игрока «{nick}», но такого ника нет. Скажи об этом по-своему."
BUSY = "Ты хотела бросить вызов на Lichess, но сейчас уже играешь партию. Скажи, что доиграешь — и тогда."
AWAY = ("Ты хотела бросить вызов на Lichess, но ты сейчас не дома ({where}), а играешь ты только из своей комнаты. "
        "Скажи, что дойдёшь до дома и тогда кинешь вызов — и оформи это действием promise (минут {minutes}).")
OUTDOOR = {"fields", "forest", "lake"}
CHALLENGE_FAIL = "Твой вызов на Lichess не прошёл (Lichess ответил: {why}). Скажи об этом коротко — возможно, у него закрыты вызовы от ботов."
CHALLENGE_NO = "Ты бросила вызов на Lichess, но {why}. Отреагируй по-своему, коротко."
OFFER = "тебе захотелось сыграть с ним в шахматы — вы давно не играли. Предложи партию по-своему; если он согласится — брось вызов действием chess"


# ---------- сила ----------
def target_edge(games):
    if games >= INTRO_GAMES:
        return NORMAL_EDGE
    return NORMAL_EDGE + (INTRO_EDGE - NORMAL_EDGE) * (INTRO_GAMES - games) / INTRO_GAMES


def update_estimate(cs, her_elo, player_score):
    """Эло-обновление оценки игрока по результату партии (1 — он выиграл, 0 — проиграл)."""
    k = 100 if cs["games"] < INTRO_GAMES else 40
    expected = 1 / (1 + 10 ** ((her_elo - cs["est"]) / 400))
    cs["est"] = max(400, min(3000, cs["est"] + k * (player_score - expected)))
    cs["games"] += 1
    key = {1: "w", 0: "l"}.get(player_score, "d")
    cs[key] = cs.get(key, 0) + 1
    return cs


def parse_tc(tc):
    m = re.search(r"(\d+)\s*\+\s*(\d+)", tc or "")
    limit, inc = (int(m.group(1)), int(m.group(2))) if m else (10, 5)
    return max(1, min(limit, 60)), max(0, min(inc, 30))


def eval_text(cp):
    if cp is None:
        return ""
    if cp > 300:
        return "Ты уверенно выигрываешь."
    if cp > 100:
        return "У тебя перевес."
    if cp >= -100:
        return "Позиция примерно равная."
    if cp >= -300:
        return "Ты немного хуже."
    return "Ты проигрываешь."


def plural(n, forms):
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return forms[1]
    return forms[2]


def plural_games(n):
    return plural(n, ("партию", "партии", "партий"))


if chess:
    PIECES = [(chess.QUEEN, 9, ("ферзь", "ферзя", "ферзей")), (chess.ROOK, 5, ("ладья", "ладьи", "ладей")),
              (chess.BISHOP, 3, ("слон", "слона", "слонов")), (chess.KNIGHT, 3, ("конь", "коня", "коней")),
              (chess.PAWN, 1, ("пешка", "пешки", "пешек"))]


def pieces_text(board, color):
    parts = [f"{n} {plural(n, f)}" if n > 1 else f[0]
             for pt, _, f in PIECES if (n := len(board.pieces(pt, color)))]
    return ", ".join(parts) or "только король"


def material_text(board, color):
    mine = {pt: len(board.pieces(pt, color)) for pt, _, _ in PIECES}
    his = {pt: len(board.pieces(pt, not color)) for pt, _, _ in PIECES}
    diff = sum(v * (mine[pt] - his[pt]) for pt, v, _ in PIECES)
    extra_me = [f"{d} {plural(d, f)}" if d > 1 else f[0] for pt, _, f in PIECES if (d := mine[pt] - his[pt]) > 0]
    extra_him = [f"{d} {plural(d, f)}" if d > 1 else f[0] for pt, _, f in PIECES if (d := his[pt] - mine[pt]) > 0]
    if diff > 0:
        head = f"по материалу впереди ТЫ: +{diff} в пересчёте на пешки"
    elif diff < 0:
        head = f"по материалу впереди ОН: +{-diff} в пересчёте на пешки"
    else:
        head = "по материалу поровну"
    tail = []
    if extra_me:
        tail.append("у тебя лишние: " + ", ".join(extra_me))
    if extra_him:
        tail.append("у него лишние: " + ", ".join(extra_him))
    return head + ("; " + "; ".join(tail) if tail else "")


def clock_text(ms):
    if ms is None or ms < 0 or ms > 10 ** 8:
        return None
    sec = int(ms // 1000)
    return f"{sec // 60}:{sec % 60:02d}"


def piece_name(board, move):
    p = board.piece_at(move.from_square)
    return {chess.QUEEN: "ферзём", chess.ROOK: "ладьёй", chess.BISHOP: "слоном", chess.KNIGHT: "конём",
            chess.KING: "королём", chess.PAWN: "пешкой"}.get(p.piece_type if p else None, "")


def stockfish_path():
    for p in (config.STOCKFISH_PATH, str(Path(__file__).resolve().parent.parent / "tools" / "stockfish.exe")):
        if p and Path(p).exists():
            return p
    return shutil.which("stockfish") or (shutil.which("/usr/games/stockfish") if Path("/usr/games/stockfish").exists() else None)


# ---------- память об игроках ----------
class Players:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _row(r):
        if not r:
            return None
        rec = {"id": r["lichess_id"], "name": r["name"], "user_id": r["user_id"], "conv_id": r["conv_id"]}
        rec.update(json.loads(r["data"] or "{}"))
        return rec

    def get(self, lid):
        return self._row(self.store.one("SELECT * FROM chess_players WHERE lichess_id=?", lid.lower()))

    def by_user(self, uid):
        return self._row(self.store.one("SELECT * FROM chess_players WHERE user_id=?", uid)) if uid else None

    def all(self):
        return [self._row(r) for r in self.store.all("SELECT * FROM chess_players ORDER BY name")]

    def save(self, rec):
        data = {k: v for k, v in rec.items() if k not in ("id", "name", "user_id", "conv_id")}
        self.store.run("INSERT OR REPLACE INTO chess_players(lichess_id, name, user_id, conv_id, data) VALUES(?,?,?,?,?)",
                       rec["id"], rec.get("name"), rec.get("user_id"), rec.get("conv_id"),
                       json.dumps(data, ensure_ascii=False))

    @staticmethod
    def new(lid, name, est):
        return {"id": lid.lower(), "name": name or lid, "user_id": None, "conv_id": None, "est": est, "games": 0,
                "w": 0, "l": 0, "d": 0, "portrait": "", "openings": {}, "moments": []}


class LichessAPI:
    def __init__(self, token):
        self.client = httpx.AsyncClient(base_url=API, headers={"Authorization": f"Bearer {token}"},
                                        timeout=httpx.Timeout(30, read=None))

    async def stream(self, path, method="GET", data=None):
        async with self.client.stream(method, path, data=data) as r:
            if r.status_code >= 400:
                body = (await r.aread()).decode(errors="ignore")
                raise RuntimeError(f"{r.status_code} {body[:200]}")
            async for line in r.aiter_lines():
                if line.strip():
                    yield json.loads(line)

    async def get(self, path, **kw):
        r = await self.client.get(path, timeout=30, **kw)
        r.raise_for_status()
        return r.json()

    async def post(self, path, data=None):
        r = await self.client.post(path, data=data, timeout=30)
        if r.status_code >= 400:
            log.warning("POST %s → %s %s", path, r.status_code, r.text[:200])
        return r

    async def close(self):
        await self.client.aclose()


class Game:
    def __init__(self, gid):
        self.gid = gid
        self.color = chess.WHITE
        self.opp = ""
        self.rec = None
        self.fen = chess.STARTING_FEN
        self.handled_ply = -1
        self.last_eval = None
        self.elo = DEFAULT_EST
        self.sans = []
        self.board = None
        self.blunders = []       # (ход, san, сколько потерял, фигура)
        self.great = []
        self.ponder = None
        self.premove = None
        self.my_clock = None
        self.last_react_ply = -100
        self.last_react_ts = 0
        self.wtime = self.btime = None
        self.own = None          # её свежий зевок
        self.own_exploited = 0   # сколько её зевков соперник наказал за партию
        self.limit = 10          # контроль, минут
        self.last_chat_ts = 0    # когда она последний раз писала в чат партии
        self.chat_busy = False


class Chess:
    def __init__(self, mind, api=None, engine_path=None):
        self.mind = mind
        self.store = mind.store
        self.api = api or (LichessAPI(config.LICHESS_TOKEN) if config.LICHESS_TOKEN else None)
        self.engine_path = engine_path
        self.players = Players(mind.store)
        self.ready = False
        self.why = "нет LICHESS_TOKEN в .env" if not self.api else "запускаются…"
        self.me = self.my_name = None
        self.games = {}
        self.recent_challenge = {}
        self.known_ids = set()   # настоящие id вызовов и партий: только такие ссылки можно отправлять
        self.engine = self.judge = None
        self.engine_lock, self.judge_lock = asyncio.Lock(), asyncio.Lock()

    @property
    def now(self):
        return self.mind.now()

    def spawn(self, coro):
        return self.mind.spawn(coro)

    # ---------- запуск ----------
    async def start(self):
        if chess is None:
            self.why = "не установлен python-chess (запусти setup.bat)"
        elif not self.api:
            self.why = "нет LICHESS_TOKEN в .env"
        else:
            path = self.engine_path or stockfish_path()
            if not path:
                self.why = "не найден Stockfish (STOCKFISH_PATH или tools\\stockfish.exe)"
            else:
                try:
                    _, self.engine = await chess.engine.popen_uci(path)
                    _, self.judge = await chess.engine.popen_uci(path)
                    me = await self.api.get("/api/account")
                    if me.get("title") != "BOT":
                        self.why = f"аккаунт {me.get('username')} ещё не бот: python -m pur.chess --upgrade"
                    else:
                        self.me, self.my_name = me["id"], me.get("username", me["id"])
                        self.migrate_v1()
                        self.ready, self.why = True, ""
                        self.spawn(self.event_loop())
                        log.info("шахматы: играю на Lichess как %s", self.my_name)
                        return True
                except Exception as e:
                    self.why = f"не удалось запустить: {str(e)[:150]}"
        log.info("шахматы выключены: %s", self.why)
        return False

    async def stop(self):
        for e in (self.engine, self.judge):
            if e:
                try:
                    await e.quit()
                except Exception:
                    pass

    def migrate_v1(self):
        """Счёт, портрет и моменты из v1 (import_v1 сложил их в legacy)."""
        if self.store.val("SELECT COUNT(*) FROM chess_players"):
            return
        row = self.store.one("SELECT data FROM legacy WHERE key='v1_chess_players'")
        if not row:
            return
        for r in json.loads(row["data"] or "[]"):
            rec = self.players.new(r["lichess_id"], r.get("name"), DEFAULT_EST)
            rec.update(json.loads(r.get("data") or "{}"))
            acc = self.store.one("SELECT user_id FROM accounts WHERE platform='telegram' AND ext_id=?", str(r.get("tg_user")))
            if acc:
                rec["user_id"] = acc["user_id"]
                conv = self.store.one("SELECT id FROM convs WHERE kind='dm' AND user_id=?", acc["user_id"])
                rec["conv_id"] = conv["id"] if conv else None
            self.players.save(rec)
            log.info("шахматы: из v1 — %s, партий %s", rec["name"], rec.get("games"))

    # ---------- кто есть кто ----------
    def asker(self, cid):
        conv = self.mind.ident.conv(cid)
        if conv and conv["kind"] == "dm":
            return conv["user_id"]
        return self.store.val("SELECT user_id FROM messages WHERE conv_id=? AND role='user' AND user_id IS NOT NULL "
                              "ORDER BY id DESC LIMIT 1", cid)

    def sniff(self, cid, uid, text):
        m = NICK_RE.search(text or "")
        if m and self.ready:
            self.spawn(self.link(cid, m.group(1), uid, quiet=True))

    async def link(self, cid, nick, uid=None, quiet=False):
        nick = nick.strip().lstrip("@")
        uid = uid or self.asker(cid)
        try:
            user = await self.api.get(f"/api/user/{nick}")
        except Exception:
            log.info("ника %s на Lichess нет", nick)
            if not quiet:
                await self.mind.speak(cid, BAD_NICK.format(nick=nick))
            return None
        lid = user["id"]
        old = self.players.by_user(uid)
        if old and old["id"] != lid:  # сменил ник — отвязываем старый
            old["user_id"] = None
            self.players.save(old)
        rec = self.players.get(lid) or self.players.new(lid, user.get("username"), self.estimate_from(user))
        rec.update(name=user.get("username", lid), user_id=uid, conv_id=cid)
        self.players.save(rec)
        log.info("шахматы: пользователь %s — это %s на Lichess", uid, rec["name"])
        return rec

    @staticmethod
    def estimate_from(user):
        perfs = user.get("perfs", {})
        best = [p for k in ("rapid", "blitz", "classical", "bullet")
                if (p := perfs.get(k)) and p.get("games", 0) >= 10 and not p.get("prov")]
        if best:
            return max(best, key=lambda p: p["games"])["rating"] - 200  # Lichess выше шкалы Stockfish
        return DEFAULT_EST

    # ---------- что на доске — чтобы она не выдумывала ----------
    def snapshot(self, g, board=None, final=False, ev=None):
        board = board or g.board or chess.Board(g.fen)
        replay = chess.Board(g.fen)
        sans = []
        for mv in board.move_stack:
            sans.append(replay.san(mv))
            replay.push(mv)
        me, him = g.color, not g.color
        color = "белыми" if me == chess.WHITE else "чёрными"
        lines = [("ПАРТИЯ ЗАКОНЧИЛАСЬ, итоговая позиция" if final else "ПАРТИЯ ИДЁТ ПРЯМО СЕЙЧАС")
                 + " — точные данные, опирайся только на них и не выдумывай позицию:",
                 f"- ты играешь {color}, он — {'чёрными' if color == 'белыми' else 'белыми'}; "
                 f"{board.fullmove_number}-й ход"
                 + ("" if final else f", сейчас ходишь {'ТЫ' if board.turn == me else 'ОН'}"),
                 f"- твои фигуры: {pieces_text(board, me)}",
                 f"- его фигуры: {pieces_text(board, him)}",
                 f"- {material_text(board, me)}"]
        ev = eval_text(g.last_eval if ev is None else ev)
        if ev and not final:
            lines.append(f"- оценка движка: {ev[:-1].lower()}")
        if board.is_check() and not final:
            lines.append(f"- шах {'тебе' if board.turn == me else 'ему'}")
        if sans:
            first = chess.Board(g.fen).turn
            start = max(0, len(sans) - 6)
            moves = [f"{san} ({'ты' if (first if i % 2 == 0 else not first) == me else 'он'})"
                     for i, san in enumerate(sans) if i >= start]
            lines.append("- последние ходы: " + ", ".join(moves))
        mine = clock_text(g.wtime if me == chess.WHITE else g.btime)
        his = clock_text(g.btime if me == chess.WHITE else g.wtime)
        if mine and his and not final:
            lines.append(f"- время: у тебя {mine}, у него {his}")
        return "\n".join(lines)

    def game_with(self, rec):
        return next((g for g in self.games.values() if g.rec and rec and g.rec["id"] == rec["id"]), None)

    # ---------- что она помнит — для системного промпта ----------
    def status_text(self, cid):
        if not self.ready:
            return ""
        rec = self.players.by_user(self.asker(cid))
        if not rec:
            return "Шахматы на Lichess: ты не знаешь его ник там — если соберётесь играть, спроси."
        parts = [f"Шахматы на Lichess: его ник — {rec['name']}."]
        if rec.get("games"):
            n = rec["games"]
            parts.append(f"Вы сыграли {n} {plural_games(n)}, счёт (ты–он): {rec.get('l', 0)}–{rec.get('w', 0)}, "
                         f"ничьих {rec.get('d', 0)}.")
        game = self.game_with(rec)
        if game:
            parts.append("Прямо сейчас вы играете партию.\n" + self.snapshot(game) + "\n")
        recent = self.mind.recent(cid, 3)
        about = any(CHESS_WORDS.search(m["content"]) for m in recent)
        if rec.get("portrait") and (game or about or self.now - self.recent_challenge.get(cid, 0) < 900
                                    or random.random() < MENTION_CHANCE):
            parts.append("Что ты помнишь о его игре (вспоминай к месту и изредка): " + rec["portrait"])
            if rec.get("moments"):
                parts.append("Запомнившиеся моменты: " + "; ".join(rec["moments"][-3:]))
        return " ".join(parts)

    def can_offer(self, conv, now):
        """Можно ли предложить сыграть самой (повод для инициативы)."""
        if not self.ready or self.games:
            return False
        rec = self.players.by_user(conv["user_id"])
        if not rec:
            return False
        st = self.mind.conv_state(conv["id"])
        last = max(rec.get("last_game", 0), st.get("chess_offer", 0))
        return now - last > 3 * 86400

    # ---------- её вызов ----------
    def busy_reason(self, iid):
        """Почему сейчас не может играть (спит, нет связи) — или None."""
        sim = self.mind.sim
        if not sim:
            return None
        if sim.asleep(iid):
            return "asleep"
        _, _, mode = sim.availability(iid, self.now)
        if mode == "none":
            return "none"
        st = sim.get(iid)
        if sim.place_at(st, self.now) in OUTDOOR:  # доска — в её комнате: из поля и леса не играет
            return "away"
        return None

    async def challenge(self, cid, tc=""):
        if not self.ready:
            return
        rec = self.players.by_user(self.asker(cid))
        if not rec:
            await self.mind.speak(cid, NO_NICK)
            return
        if len(self.games) >= MAX_GAMES:
            await self.mind.speak(cid, BUSY)
            return
        iid = self.mind.ident.conv(cid)["instance_id"]
        if self.busy_reason(iid) == "away":
            sim = self.mind.sim
            place = sim.place_at(sim.get(iid), self.now)
            minutes = max(5, round(sim.walk_home(place) + 2)) if hasattr(sim, "walk_home") else 15
            await self.mind.speak(cid, AWAY.format(where=sim.place(place).get("name", place), minutes=minutes))
            return
        rec["conv_id"] = cid
        self.players.save(rec)
        self.recent_challenge[cid] = self.now
        limit, inc = parse_tc(tc)
        self.spawn(self._challenge_stream(cid, rec, limit, inc))

    async def _challenge_stream(self, cid, rec, limit, inc):
        """Вызов с keepAliveStream: живёт, пока открыт поток (без него сгорает за 20 сек)."""
        data = {"rated": "false", "clock.limit": limit * 60, "clock.increment": inc,
                "color": "random", "variant": "standard", "keepAliveStream": "true"}
        done, sent_link = None, False

        async def run():
            nonlocal done, sent_link
            async for ev in self.api.stream(f"/api/challenge/{rec['id']}", "POST", data):
                ch = ev.get("challenge", ev)
                if not sent_link and ch.get("id"):
                    self.known_ids.add(ch["id"])
                    url = ch.get("url") or f"{API}/{ch['id']}"
                    log.info("вызов %s на %s+%s: %s", rec["name"], limit, inc, url)
                    await self.send_link(cid, url)
                    sent_link = True
                if "done" in ev:
                    done = ev["done"]
                    return

        try:
            await asyncio.wait_for(run(), CHALLENGE_WAIT)
        except asyncio.TimeoutError:
            done = "timeout"
        except Exception as e:
            log.warning("вызов не прошёл: %s", e)
            await self.mind.speak(cid, CHALLENGE_FAIL.format(why=str(e)[:150]))
            return
        log.info("вызов %s: %s", rec["name"], done)
        if done in ("declined", "timeout", "canceled"):
            why = {"declined": "он отклонил вызов",
                   "timeout": "он так и не принял вызов за 10 минут"}.get(done, "вызов отменили")
            await self.mind.speak(cid, CHALLENGE_NO.format(why=why))

    async def send_link(self, cid, url):
        """Ссылка на вызов — отдельным сообщением, чтобы принять в одно касание."""
        async with self.mind.lock(cid):
            chat = self.mind.target_chat(cid)
            if not chat:
                return
            ext = await self.mind.platforms[chat["platform"]].send(chat["ext_id"], url)
            self.mind.add_message(cid, "assistant", url, chat["platform"], chat["ext_id"], ext)

    def link_ok(self, url, cid=None):
        """Ссылку на Lichess можно отправить, только если она настоящая: профиль, известный вызов или партия,
        или её прислал сам собеседник. Иначе модель её выдумала (7 ноября: две ссылки, обе 404)."""
        path = re.sub(r"^(?:https?://)?(?:www\.)?lichess\.org/?", "", url, flags=re.I).strip("/")
        if not path or path.startswith("@/"):
            return True
        seg = [p for p in path.split("/") if p]
        ids = {seg[0][:8]} | ({seg[1][:8]} if len(seg) > 1 and seg[0] == "game" else set())
        if ids & {i[:8] for i in self.known_ids}:
            return True
        if cid is not None:
            mine = self.store.all("SELECT content FROM messages WHERE conv_id=? AND role='user' "
                                  "ORDER BY id DESC LIMIT 200", cid)
            if any(path[:8] in (m["content"] or "") for m in mine):
                return True
        return False

    # ---------- события аккаунта ----------
    async def event_loop(self):
        wait = 5
        while True:
            try:
                async for ev in self.api.stream("/api/stream/event"):
                    wait = 5
                    await self.on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("поток событий Lichess: нет связи (%s%s)", type(e).__name__, f": {str(e)[:120]}" if str(e) else "")
            await asyncio.sleep(wait)
            wait = min(wait * 2, 300)

    async def on_event(self, ev):
        t = ev.get("type")
        if t == "challenge":
            ch = ev["challenge"]
            if (ch.get("challenger") or {}).get("id") == self.me:
                return  # это её собственный вызов
            rec = self.players.get((ch.get("challenger") or {}).get("id") or "")
            iid = self.instance_of(rec)
            busy = self.busy_reason(iid) if iid else None
            if ch["variant"]["key"] != "standard":
                reason = "standard"
            elif len(self.games) >= MAX_GAMES or busy:
                reason = "later"
            else:
                reason = None
            if reason:
                log.info("вызов от %s отклонён: %s", (ch.get("challenger") or {}).get("name"),
                         {"asleep": "она спит", "none": "нет связи"}.get(busy, reason))
                await self.api.post(f"/api/challenge/{ch['id']}/decline", data={"reason": reason})
            else:
                await self.api.post(f"/api/challenge/{ch['id']}/accept")
        elif t == "gameStart":
            gid = ev["game"].get("gameId") or ev["game"].get("id")
            if gid:
                self.known_ids.add(gid)
            if gid and gid not in self.games:
                g = Game(gid)
                self.games[gid] = g
                self.spawn(self.play(g))

    def instance_of(self, rec):
        if rec and rec.get("conv_id"):
            conv = self.mind.ident.conv(rec["conv_id"])
            if conv:
                return conv["instance_id"]
        return self.mind.owner_instance()

    # ---------- партия ----------
    async def play(self, g):
        try:
            async for ev in self.api.stream(f"/api/bot/game/stream/{g.gid}"):
                t = ev.get("type")
                if t == "gameFull":
                    await self.setup(g, ev)
                    state = ev["state"]
                elif t == "gameState":
                    state = ev
                elif t == "chatLine":
                    self.spawn(self.on_chat(g, ev))
                    continue
                else:
                    continue
                if await self.on_state(g, state):
                    break
        except Exception:
            log.exception("партия %s", g.gid)
        finally:
            self.games.pop(g.gid, None)
            self.release(g)

    async def setup(self, g, ev):
        g.color = chess.WHITE if (ev.get("white") or {}).get("id") == self.me else chess.BLACK
        opp = ev["black"] if g.color == chess.WHITE else ev["white"]
        lid = (opp.get("id") or "anon").lower()
        g.opp = opp.get("name") or lid
        if ev.get("initialFen", "startpos") != "startpos":
            g.fen = ev["initialFen"]
        g.limit = ((ev.get("clock") or {}).get("initial") or 600000) / 60000
        rec = self.players.get(lid)
        if not rec:
            est = DEFAULT_EST
            try:
                est = self.estimate_from(await self.api.get(f"/api/user/{lid}"))
            except Exception:
                pass
            rec = self.players.new(lid, g.opp, est)
            self.players.save(rec)
        g.rec = rec
        g.elo = rec["est"] + target_edge(rec["games"])
        log.info("партия %s с %s: я %s, сила ~%d (оценка игрока %d)", g.gid, g.opp,
                 "белыми" if g.color else "чёрными", g.elo, rec["est"])
        self.occupy(g)
        first = "это ваша первая партия" if not rec["games"] else f"это ваша {rec['games'] + 1}-я партия"
        self.spawn(self.react(g, chess.Board(g.fen), f"партия только началась, {first}", "start"))

    # ---------- партия как занятие в её жизни ----------
    def occupy(self, g):
        iid = self.instance_of(g.rec)
        sim = self.mind.sim
        if sim and iid and hasattr(sim, "external"):
            sim.external(iid, "chess", minutes=g.limit * 2 + 10, extra={"opponent": g.opp})

    def release(self, g, result=None):
        iid = self.instance_of(g.rec)
        sim = self.mind.sim
        if sim and iid and hasattr(sim, "release"):
            sim.release(iid, "chess", result=result)

    def board_from(self, g, moves):
        board = chess.Board(g.fen)
        g.sans = []
        for uci in moves.split():
            mv = chess.Move.from_uci(uci)
            g.sans.append(board.san(mv))
            board.push(mv)
        return board

    async def on_state(self, g, s):
        board = self.board_from(g, s.get("moves", ""))
        g.board = board
        g.wtime, g.btime = s.get("wtime"), s.get("btime")
        if s.get("status") not in ("created", "started"):
            await self.finish(g, s, board)
            return True
        if s.get("bdraw" if g.color == chess.WHITE else "wdraw"):  # ничья: только если сама не выигрывает
            ev = await self.evaluate(board, g.color)
            answer = "yes" if ev is not None and ev < 80 and board.fullmove_number > 20 else "no"
            await self.api.post(f"/api/bot/game/{g.gid}/draw/{answer}")
        ply = len(board.move_stack)
        if board.turn != g.color or ply == g.handled_ply:
            return False
        g.handled_ply = ply
        t0 = self.now
        events = await self.react_to_opponent(g, board) if ply else {}
        before = g.last_eval
        move, think = await self.choose(g, board, s)
        san = board.san(move)
        after = board.copy()
        after.push(move)
        after_eval = await self.evaluate(after, g.color)
        reaction = self.pick_reaction(g, after, san, before, after_eval, events)
        prep = self.spawn(self.prepare_reaction(g, after, after_eval, *reaction)) if reaction else None
        rest = think - (self.now - t0)  # «думает»: за это время успевает и ход, и реплика
        if rest > 0:
            await self.mind.clock.sleep(rest)
        board.push(move)
        await self.api.post(f"/api/bot/game/{g.gid}/move/{move.uci()}")
        g.last_eval = after_eval
        if prep:
            self.spawn(self.send_prepared(prep))
        self.occupy(g)  # партия затянулась — она всё ещё за доской
        self.spawn(self.plan_premove(g, board.copy()))
        return False

    def pick_reaction(self, g, after, san, before, after_eval, events):
        ply = len(after.move_stack)
        his = events.get("last", "")
        if before is not None and after_eval is not None and after_eval - before <= -200 and not g.own:
            g.own = {"san": san, "ply": ply, "before": before, "after": after_eval, "missed": False}
        own = g.own
        if own and events.get("own_exploited"):
            g.own = None
            return (f"своим прошлым ходом {own['san']} ты зевнула, и он сразу этим воспользовался ({his}). "
                    f"Сейчас ты сходила {san}", "own_exploited")
        if own and ply >= own["ply"] + 4 and after_eval is not None:
            if after_eval >= own["before"] - 100:
                g.own = None
                how = "он этого не заметил" if own["missed"] else "ты отыгралась"
                return f"пару ходов назад ты зевнула ходом {own['san']}, но {how}, и ты всё починила ходом {san}", "own_fixed"
            if ply >= own["ply"] + 12:
                g.own = None
        if events.get("blunder") is not None and after_eval is not None and after_eval >= events["blunder"] - 120:
            return f"он ошибся ходом {his}, и ты сразу этим воспользовалась: {san}", "blunder"
        if events.get("great"):
            return f"он сделал сильный ход {his}; ты ответила {san}", "great"
        if g.my_clock is not None and g.my_clock < 20:
            return f"у тебя почти кончилось время, ты сходила {san}", "time_trouble"
        if his:
            return f"он сходил {his}, ты ответила {san}, ничего особенного", "quiet"
        return None

    async def evaluate(self, board, color):
        try:
            async with self.judge_lock:
                info = await self.judge.analyse(board, chess.engine.Limit(time=0.2))
            return info["score"].pov(color).score(mate_score=3000)
        except Exception:
            return None

    async def react_to_opponent(self, g, board):
        now = await self.evaluate(board, g.color)
        if now is None or g.last_eval is None:
            g.last_eval = now
            return {"last": g.sans[-1] if g.sans else ""}
        delta = now - g.last_eval
        ply = len(board.move_stack)
        last = g.sans[-1] if g.sans else ""
        move_no = (ply + 1) // 2
        prev = board.copy()
        mv = prev.pop()
        events = {"last": last}
        if g.own and len(board.move_stack) == g.own["ply"] + 1:
            if now <= g.own["after"] + 100:
                events["own_exploited"] = True
                g.own_exploited += 1
            elif now >= g.own["before"] - 100:
                g.own["missed"] = True
        if delta >= 250:
            g.blunders.append((move_no, last, int(delta), piece_name(prev, mv)))
            events["blunder"] = now
        elif delta <= -200 and not events.get("own_exploited"):
            g.great.append((move_no, last, int(-delta), piece_name(prev, mv)))
            events["great"] = True
        g.last_eval = now
        return events

    async def engine_move(self, g, board, limit):
        opt = self.engine.options.get("UCI_Elo")
        emin, emax = (opt.min, opt.max) if opt else (1320, 3190)
        async with self.engine_lock:
            if opt:
                await self.engine.configure({"UCI_LimitStrength": True, "UCI_Elo": int(max(emin, min(emax, g.elo)))})
            else:
                await self.engine.configure({"Skill Level": int(max(0, min(20, (g.elo - 1300) / 85)))})
            res = await self.engine.play(board, chess.engine.Limit(time=limit))
        return res.move, res.ponder

    async def choose(self, g, board, s):
        white = g.color == chess.WHITE
        my_ms = s.get("wtime" if white else "btime") or 0
        inc_ms = s.get("winc" if white else "binc") or 0
        clock = my_ms / 1000 if 0 < my_ms < 10 ** 8 else None
        inc = inc_ms / 1000
        g.my_clock = clock
        pre = self.take_premove(g, board, clock)
        if pre:
            log.info("партия %s: премув %s", g.gid, board.san(pre))
            g.ponder = None
            return pre, 0 if self.mind.fast else random.uniform(0.05, 0.25)
        move = ponder = None
        opt = self.engine.options.get("UCI_Elo")
        emin = opt.min if opt else 1320
        if g.elo < emin and random.random() < min(0.5, (emin - g.elo) / 800):  # ниже силы движка — иногда не лучший ход
            async with self.judge_lock:
                infos = await self.judge.analyse(board, chess.engine.Limit(time=0.2), multipv=5)
            cands = [i["pv"][0] for i in infos[1:] if i.get("pv")]
            if cands:
                move = random.choice(cands)
        if move is None:
            limit = min(1.5, max(0.1, clock * 0.01)) if clock else 1.0
            move, ponder = await self.engine_move(g, board, limit)
        g.ponder = ponder
        think = 0.3 if self.mind.fast else self.human_time(g, board, move, clock, inc)
        return move, think

    @staticmethod
    def human_time(g, board, move, clock, inc):
        """Сколько секунд «думать» над ходом — как человек, а не равномерно."""
        if board.legal_moves.count() == 1:
            return random.uniform(0.3, 1.2)
        base = min(clock * 0.015 + inc * 0.4, 15) if clock else 4.0
        opening = board.fullmove_number <= 6
        recapture = False
        if board.move_stack:
            last = board.peek()
            prev = board.copy(stack=True)
            prev.pop()
            recapture = prev.is_capture(last) and board.is_capture(move) and move.to_square == last.to_square
        if opening or recapture:
            base = min(base * 0.15, 2.0)
        elif board.is_check():
            base *= 0.6
        elif board.is_capture(move) or board.gives_check(move):
            base *= 0.8
        else:
            base *= 0.7 + min(board.legal_moves.count(), 40) / 80
        t = base * random.lognormvariate(0, 0.5)
        if not recapture and not opening and random.random() < LONG_THINK:
            t *= random.uniform(2.5, 4)
        if clock:
            if clock < 10:
                t = min(t, random.uniform(0.3, 1.0))
            elif clock < 30:
                t = min(t, clock * 0.05)
            t = min(t, clock * 0.12 + inc * 0.8)
        return max(0.3, min(t, 45))

    async def plan_premove(self, g, board):
        g.premove = None
        ponder = g.ponder
        if not ponder or ponder not in board.legal_moves:
            return
        ply = len(board.move_stack)
        if not (board.is_capture(ponder) or (g.my_clock is not None and g.my_clock < 30) or random.random() < 0.1):
            return
        b = board.copy()
        b.push(ponder)
        if b.is_game_over():
            return
        try:
            answer, _ = await self.engine_move(g, b, 0.2)
        except Exception:
            return
        if g.board is not None and len(g.board.move_stack) != ply:
            return
        g.premove = (ponder.uci(), answer.uci())

    @staticmethod
    def take_premove(g, board, clock):
        pre, g.premove = g.premove, None
        if not pre or not board.move_stack or board.peek().uci() != pre[0]:
            return None
        mv = chess.Move.from_uci(pre[1])
        if mv not in board.legal_moves:
            return None
        recapture = board.is_capture(mv) and mv.to_square == board.peek().to_square
        p = (PREMOVE_RECAPTURE if recapture else
             PREMOVE_TIME_TROUBLE if clock is not None and clock < 20 else PREMOVE_OTHER)
        return mv if random.random() < p else None

    # ---------- конец партии ----------
    async def opening_of(self, gid):
        try:
            data = await self.api.get(f"/game/export/{gid}", params={"opening": "true"},
                                      headers={"Accept": "application/json"})
            return (data.get("opening") or {}).get("name")
        except Exception as e:
            log.warning("дебют партии: %s", e)
            return None

    async def finish(self, g, s, board):
        status, winner = s.get("status"), s.get("winner")
        if status in ("aborted", "noStart") or not g.rec:
            log.info("партия %s отменена", g.gid)
            return
        her = "white" if g.color == chess.WHITE else "black"
        player_score = 0.5 if not winner else (0 if winner == her else 1)
        rec = self.players.get(g.rec["id"]) or g.rec
        est_before = float(rec.get("est", DEFAULT_EST))
        expected = 1 / (1 + 10 ** ((g.elo - est_before) / 400))
        update_estimate(rec, g.elo, player_score)
        result = {0: "ты выиграла", 1: "ты проиграла"}.get(player_score, "ничья")
        how = {"mate": "матом", "resign": "сдачей", "outoftime": "по времени", "timeout": "по времени",
               "stalemate": "патом"}.get(status, "")
        result_text = f"{result} {how}".strip()
        opening = await self.opening_of(g.gid) or "неизвестно"
        if opening != "неизвестно":
            rec.setdefault("openings", {})[opening] = rec.get("openings", {}).get(opening, 0) + 1
        day = f"{self.mind.clock.now().day}.{self.mind.clock.now().month:02d}"
        moments, highlights = [], []
        if g.blunders:
            n, san, cp, piece = max(g.blunders, key=lambda b: b[2])
            moments.append(f"{day}: {g.opp} зевнул {n}-м ходом {san}" + (f" ({piece})" if piece else ""))
            highlights.append(f"его худший ход — {n}. {san}")
        if g.great:
            n, san, cp, piece = max(g.great, key=lambda b: b[2])
            moments.append(f"{day}: {g.opp} нашёл сильный ход {n}. {san}")
            highlights.append(f"его лучший ход — {n}. {san}")
        rec["moments"] = (rec.get("moments", []) + moments)[-12:]
        rec["last_game"] = self.now
        await self.update_portrait(rec, g, result_text, opening, board)
        self.players.save(rec)
        log.info("партия %s: %s, оценка %s теперь %d", g.gid, status, rec["name"], rec["est"])

        her_res = {0: "выиграла", 1: "проиграла"}.get(player_score, "сыграла вничью")
        self.release(g, result=f"{her_res} {how}".strip())
        iid = self.instance_of(rec)
        if iid:  # в журнал её жизни
            self.store.run("INSERT INTO events(instance_id, ts, kind, text, data, significance, source, told) "
                           "VALUES(?,?,?,?,?,?,?,1)", iid, self.now, "chess_game",
                           f"партия на Lichess с {rec['name']}: {her_res} {how}".strip() + f", {board.fullmove_number} ходов",
                           json.dumps({"game": g.gid, "opening": opening}, ensure_ascii=False), 3, "game")
            if self.mind.sim:  # настроение: выиграла — радость, проиграла — немного досады
                st = self.mind.sim.get(iid)
                dv = {0: 0.15, 1: -0.1}.get(player_score, 0.05)
                st["mood"]["v"] = max(-1, min(1, st["mood"]["v"] + dv))
                st["needs"]["social"] = max(0, st["needs"].get("social", 0) - 0.3)
                self.mind.sim.save(iid, st)
            self._record_cognition(iid, rec, g, player_score, expected, est_before, result_text, opening, board)
        cid = rec.get("conv_id")
        if cid and rec.get("user_id"):
            gain = float(((self.mind.char.get("bond") or {}).get("passive") or {}).get("game", 5))
            self.mind.add_bond(iid, rec["user_id"], gain, "сыграли в шахматы")
            score = f"{rec.get('l', 0)}–{rec.get('w', 0)}" + (f", ничьих {rec['d']}" if rec.get("d") else "")
            self.recent_challenge[cid] = self.now
            await self.mind.speak(cid, AFTER_GAME.format(
                snapshot=self.snapshot(g, board, final=True), result=result_text, moves=board.fullmove_number,
                opening=opening, highlights=("Запомнилось: " + ", ".join(highlights) + ". ") if highlights else "",
                score=score))

    async def update_portrait(self, rec, g, result_text, opening, board):
        game = [f"Итог: {result_text} (для {self.mind.char.name}), ходов: {board.fullmove_number}.",
                f"Он играл {'чёрными' if g.color == chess.WHITE else 'белыми'}, дебют: {opening}."]
        if g.blunders:
            game.append("Его ошибки: " + "; ".join(f"{n}. {san} (-{cp / 100:.1f})" for n, san, cp, _ in g.blunders[:5]))
        if g.great:
            game.append("Его сильные ходы: " + "; ".join(f"{n}. {san} (+{cp / 100:.1f})" for n, san, cp, _ in g.great[:5]))
        top = sorted(rec.get("openings", {}).items(), key=lambda x: -x[1])[:3]
        if top:
            game.append("Дебюты за все партии: " + ", ".join(f"{k} ({v})" for k, v in top))
        game.append(f"Всего партий: {rec['games']}, счёт (она–он): {rec.get('l', 0)}–{rec.get('w', 0)}.")
        try:
            text = await self.mind.llm.chat("smart", [{"role": "user", "content": PORTRAIT.format(
                name=self.mind.char.name, player=rec["name"], old=rec.get("portrait") or "(пока нет)",
                game="\n".join(game))}], max_tokens=250, temperature=0.4)
            if text and text.strip():
                rec["portrait"] = text.strip()[:700]
        except Exception as e:
            log.warning("шахматный портрет: %s", e)

    def _record_cognition(self, iid, rec, g, player_score, expected, est_before, result_text, opening, board):
        cog = getattr(self.mind, "cognition", None)
        if cog is None or not iid:
            return
        try:
            metacog = getattr(cog, "metacog", None)
            beliefs = getattr(cog, "beliefs", None)
            now = self.now
            about_uid = rec.get("user_id")
            surprise_delta = abs(float(player_score) - float(expected))
            own_exp = int(getattr(g, "own_exploited", 0) or 0)
            blunders = list(getattr(g, "blunders", None) or [])
            big_blunders = len(blunders) >= 2 or any(cp >= 400 for _, _, cp, _ in blunders)

            phase_counts = {"в дебюте": 0, "в миттельшпиле": 0, "в эндшпиле": 0}
            for n, _, _, _ in blunders:
                if n <= 10:
                    phase_counts["в дебюте"] += 1
                elif n <= 25:
                    phase_counts["в миттельшпиле"] += 1
                else:
                    phase_counts["в эндшпиле"] += 1
            dominant_phase = max(phase_counts.items(), key=lambda x: x[1])[0] if blunders else ""

            lesson = ""
            if own_exp > 0:
                lesson = (
                    f"В шахматах против {rec['name']} нельзя оставлять тактические зевки — "
                    f"соперник сразу их наказывает ({own_exp}x, дебют {opening})"
                )
            elif surprise_delta >= 0.4 and player_score == 1:
                lesson = (
                    f"Соперник {rec['name']} играет сильнее оценки (~{round(est_before)}) "
                    f"в дебюте {opening} — стоит играть аккуратнее и избегать лишнего риска"
                )
            elif surprise_delta >= 0.4 and player_score == 0:
                lesson = (
                    f"Против {rec['name']} в дебюте {opening} активная игра дала результат лучше оценки (~{round(est_before)})"
                )
            elif blunders:
                lesson = (
                    f"Соперник {rec['name']} чаще ошибается {dominant_phase} (дебют {opening}) — "
                    f"выгодно поддерживать тактическое напряжение"
                )

            if surprise_delta >= 0.4 or own_exp > 0 or big_blunders:
                surprise = min(1.0, max(0.5, surprise_delta if surprise_delta >= 0.4 else (0.7 if own_exp > 0 else 0.55)))
                expected_txt = (
                    f"ожидаемый счёт соперника {rec['name']} {expected:.2f} "
                    f"(сила {round(g.elo)} против оценки {round(est_before)})"
                )
                actual_txt = (
                    f"итог {player_score} ({result_text}), наказанных моих зевков: {own_exp}, "
                    f"зевков соперника: {len(blunders)}"
                )
                if metacog is not None and hasattr(metacog, "record_error"):
                    metacog.record_error(
                        iid,
                        "chess",
                        expected_txt,
                        actual_txt,
                        surprise=surprise,
                        lesson_text=lesson or None,
                        about_user_id=about_uid,
                        now=now,
                    )
                elif beliefs is not None and hasattr(beliefs, "add_or_reinforce") and lesson:
                    beliefs.add_or_reinforce(iid, "chess", lesson, confidence=0.6, about_user_id=about_uid, now=now)
            elif lesson and beliefs is not None and hasattr(beliefs, "add_or_reinforce"):
                beliefs.add_or_reinforce(iid, "chess", lesson, confidence=0.58, about_user_id=about_uid, now=now)
        except Exception:
            log.exception("шахматы: ошибка обновления когнитивных уроков")

    # ---------- реакции на ходы в переписке ----------
    def react_target(self, g, kind, board):
        rec = (self.players.get(g.rec["id"]) if g.rec else None) or g.rec
        cid = rec.get("conv_id") if rec else None
        if not cid:
            return None
        conv = self.mind.ident.conv(cid)
        talk = self.mind.char.tempo(self.mind.bond(conv))["talk"] if conv else 1.0
        if random.random() > REACT_CHANCE.get(kind, 0) * talk:
            return None
        ply = len(board.move_stack)
        if (kind != "start" and ply - g.last_react_ply < REACT_GAP_PLY) or self.now - g.last_react_ts < REACT_GAP_SEC:
            return None
        if self.mind.lock(cid).locked():
            return None
        g.last_react_ply, g.last_react_ts = ply, self.now
        return cid

    async def prepare_reaction(self, g, board, ev, event, kind):
        """Пока она «думает» над ходом, готовит реплику — чтобы отправить её вместе с ходом."""
        cid = self.react_target(g, kind, board)
        if not cid:
            return None
        situation = MOVE_REACT.format(snapshot=self.snapshot(g, board, ev=ev), event=event)
        if self.in_lichess_chat:
            situation += "\n" + IN_GAME_CHAT
        try:
            rep = await self.mind.think(cid, self.mind.recent(cid), situation, style=REACT_STYLE)
        except Exception:
            log.exception("реакция на ход")
            return None
        return (cid, rep, kind) if rep else None

    async def send_prepared(self, prep):
        try:
            ready = await prep
        except Exception:
            return
        if not ready:
            return
        cid, rep, kind = ready
        g = next((x for x in self.games.values() if x.rec and x.rec.get("conv_id") == cid), None)
        if self.in_lichess_chat and g:
            res = await self.say_in_game(g, cid, rep)
        else:
            async with self.mind.lock(cid):
                res = await self.mind.act(cid, rep)
        log.info("реакция на ход (%s): %s", kind, res)

    async def react(self, g, board, event, kind):
        cid = self.react_target(g, kind, board)
        if not cid:
            return
        situation = MOVE_REACT.format(snapshot=self.snapshot(g, board), event=event)
        try:
            if self.in_lichess_chat:
                rep = await self.mind.think(cid, self.mind.recent(cid), situation + "\n" + IN_GAME_CHAT, style=REACT_STYLE)
                if rep:
                    await self.say_in_game(g, cid, rep)
            else:
                await self.mind.speak(cid, situation, style=REACT_STYLE)
        except Exception:
            log.exception("реакция на ход")

    # ---------- чат партии на Lichess (с 8 ноября: реплики во время партии — там, а не в личке) ----------
    @property
    def in_lichess_chat(self):
        return config.CHESS_CHAT != "telegram"

    async def say_in_game(self, g, cid, rep):
        """Её реплика — в чат партии (room=player). В переписку она тоже записывается, с пометкой, — чтобы помнила."""
        if rep.decision != "reply" or not rep.messages:
            return "silent"
        if self.mind.fake_links(cid, rep):
            self.mind.scrub_links(cid, rep)
        text = " ".join(t for t, _ in rep.messages).strip()
        text = re.sub(r"\s+", " ", text)[:CHAT_MAX].strip()
        if not text:
            return "silent"
        wait = g.last_chat_ts + CHAT_GAP - self.now
        if wait > 0:
            await self.mind.clock.sleep(wait)
        try:
            await self.api.post(f"/api/bot/game/{g.gid}/chat", data={"room": "player", "text": text})
        except Exception as e:
            log.warning("чат партии: не отправилось (%s)", str(e)[:120])
            return "failed"
        g.last_chat_ts = self.now
        self.mind.add_message(cid, "assistant", CHAT_TAG + text)
        log.info("в чат партии %s: %s", g.gid, text)
        return "sent"

    async def on_chat(self, g, ev):
        """Он написал в чат партии: запомнить в переписке и, может быть, ответить там же."""
        who = (ev.get("username") or "").lower()
        text = (ev.get("text") or "").strip()
        if ev.get("room") != "player" or not text or who in (str(self.me).lower(), str(self.my_name).lower(), "lichess"):
            return
        cid = (g.rec or {}).get("conv_id")
        if not cid:
            return
        st = self.mind.conv_state(cid)
        all_answered = self.mind.last_user_id(cid) <= st.get("answered_id", 0)
        mid = self.mind.add_message(cid, "user", CHAT_TAG + text[:500], user_id=(g.rec or {}).get("user_id"))
        if all_answered:  # отвечает в чате партии — личке отвечать на это не нужно
            self.mind.patch_conv(cid, answered_id=mid)
        log.info("чат партии %s, %s: %s", g.gid, g.opp, text[:200])
        if g.chat_busy:
            return
        g.chat_busy = True
        try:
            board = g.board or chess.Board(g.fen)
            situation = CHAT_REPLY.format(snapshot=self.snapshot(g, board), text=text[:300]) + "\n" + IN_GAME_CHAT
            rep = await self.mind.think(cid, self.mind.recent(cid), situation, style=REACT_STYLE)
            if rep:
                await self.say_in_game(g, cid, rep)
        except Exception:
            log.exception("ответ в чате партии")
        finally:
            g.chat_busy = False

    # ---------- для пульта ----------
    def status(self):
        out = {"ready": self.ready, "why": self.why, "me": self.my_name, "games": [], "players": []}
        for g in self.games.values():
            b = g.board or chess.Board(g.fen)
            out["games"].append({"id": g.gid, "opp": g.opp, "color": "белыми" if g.color == chess.WHITE else "чёрными",
                                 "move": b.fullmove_number, "eval": eval_text(g.last_eval), "url": f"{API}/{g.gid}"})
        for r in self.players.all():
            out["players"].append({"id": r["id"], "name": r["name"], "linked": bool(r.get("user_id")),
                                   "games": r.get("games", 0), "her": r.get("l", 0), "his": r.get("w", 0),
                                   "draws": r.get("d", 0), "est": round(r.get("est", 0)), "portrait": r.get("portrait", ""),
                                   "moments": r.get("moments", [])[-3:]})
        return out


async def _upgrade():
    api = LichessAPI(config.LICHESS_TOKEN)
    me = await api.get("/api/account")
    if me.get("title") == "BOT":
        print(f"{me['username']} уже бот-аккаунт.")
        return
    print(f"Аккаунт: {me['username']}. Перевод в БОТ НЕОБРАТИМ, на нём нельзя будет играть как человек.")
    print("Это должен быть отдельный аккаунт компаньона без сыгранных партий, а не твой.")
    if input("Напиши «да», чтобы продолжить: ").strip().lower() != "да":
        print("Отменено.")
        return
    r = await api.post("/api/bot/account/upgrade")
    print("Готово!" if r.status_code < 400 else f"Ошибка: {r.status_code} {r.text[:200]}")


if __name__ == "__main__":
    if "--upgrade" in sys.argv:
        asyncio.run(_upgrade())
    else:
        print("Шахматы запускаются вместе с ботом (run.bat); здесь только: python -m pur.chess --upgrade")
