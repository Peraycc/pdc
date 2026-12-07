"""Общение: путь сообщения от платформы до её ответа.

приём → кто это и какой разговор → доступность (сон) → «прочитала» → контекст → модель (JSON)
→ действия (память, имя, события жизни, обещания, поиск) → манера печати → доставка с «печатает…»

Этап M1: жизни ещё нет (это M2), поэтому доступность — только сон по распорядку, а «чем занята»
она берёт из каркаса дня и журнала. Всё, что она о себе придумывает, записывается в журнал.
"""
import asyncio
import json
import logging
import math
import random
import re
from dataclasses import dataclass, field

from . import config, prompts
from .clock import FakeClock
from .cognition.contracts import is_agi_enabled
from .humanize import add_glitch, add_typo, humanize
from .repeats import Repeats
from .textutil import ago, date_line, human_gap, parse_json, plural

log = logging.getLogger("mind")

WINDOW = 40                 # сколько последних сообщений видит
SESSION_GAP = 30 * 60       # пауза, после которой разговор считается новым
ACTIVE_GAP = 150            # она ответила недавно — идёт живая переписка
GROUP_CHANCE = 0.12         # шанс вмешаться в группе, если к ней не обращались
GROUP_CHANCE_ACTIVE = 0.5   # …если она только что участвовала
SEARCH_COOLDOWN = 60
MAX_LATER_MIN = 90
MAX_PROMISE_MIN = 24 * 60
URGENT_RE = re.compile(
    r"не хочу (больше )?жить|жить не хочу|хочу умереть(?! (от|со) смех)|покончить с собой|"
    r"покончу с собой|суицид(?!\w*\s+сквад)|самоубий|убить себя|убью себя|выпилиться|выпилюсь|вскр\w* вен|"
    r"наглота\w* таблет|прыгн\w* (с|из) (крыши|окна|моста)", re.I)
CLOSERS = {"ок", "окей", "оке", "ага", "угу", "пон", "понял", "поняла", "ясно", "спс", "спасибо",
           "лол", "хорошо", "ладно", "давай", "норм", "ну ок", ")", "))", "👍", "+"}
TAG_RE = re.compile(r"</?(?:мысль|поиск|запомнить|имя|реакция|шахматы|личесс)[^>]*>", re.I)


@dataclass
class Reply:
    thought: str = ""
    decision: str = "reply"
    messages: list = field(default_factory=list)   # [(текст, метка «м3» или "")]
    reaction: str = ""
    later: dict = field(default_factory=dict)
    actions: list = field(default_factory=list)
    refs: dict = field(default_factory=dict)        # метка → id сообщения на платформе
    max_parts: int = 4
    answered_user: bool = False                     # speak(): в переписке были его неотвеченные — это был ответ ему
    confidence: float | None = None
    uncertainty: str = ""
    expectation: str = ""


TEXT_RE = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"')
THOUGHT_RE = re.compile(r'"thought"\s*:\s*"((?:[^"\\]|\\.)*)"')


def looks_json(raw):
    t = (raw or "").strip().lstrip("`").removeprefix("json").strip()
    return t.startswith("{") or '"messages"' in t or '"decision"' in t


def parse_reply(raw):
    """Ответ модели → Reply. Не JSON — считаем обычным текстом (сообщения через пустую строку)."""
    data = parse_json(raw)
    if data is None and looks_json(raw):  # сломанный JSON: спасаем тексты сообщений, сам JSON никогда не отправляем
        texts = [json.loads(f'"{t}"', strict=False) if "\\" in t else t for t in TEXT_RE.findall(raw or "")]
        thought = (THOUGHT_RE.search(raw or "") or [None, ""])[1]
        return Reply(thought=thought, decision="reply" if texts else "silent", messages=[(t, "") for t in texts if t.strip()])
    if data is None:
        text = TAG_RE.sub("", re.sub(r"<мысль>.*?</мысль>", "", raw or "", flags=re.S)).strip()
        parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        return Reply(decision="reply" if parts else "silent", messages=[(p, "") for p in parts])
    msgs = []
    for m in data.get("messages") or []:
        if isinstance(m, str):
            m = {"text": m}
        if isinstance(m, dict) and str(m.get("text") or "").strip():
            msgs.append((str(m["text"]).strip(), str(m.get("reply_to") or "").strip()))
    decision = str(data.get("decision") or "").lower().strip()
    if decision not in ("reply", "react", "silent", "later"):
        decision = "reply" if msgs else "silent"
    if decision == "reply" and not msgs:
        decision = "react" if data.get("reaction") else "silent"
    later = data.get("later") if isinstance(data.get("later"), dict) else {}
    actions = [a for a in data.get("actions") or [] if isinstance(a, dict) and a.get("type")]
    raw_conf = data.get("confidence")
    conf = None
    if raw_conf is not None and not isinstance(raw_conf, bool) and raw_conf != "":
        try:
            c = float(raw_conf)
            if math.isfinite(c):
                conf = max(0.0, min(1.0, c))
        except (TypeError, ValueError):
            conf = None
    uncertainty = " ".join(str(data.get("uncertainty") or "").split()).strip()[:240]
    expectation = " ".join(str(data.get("expectation") or "").split()).strip()[:240]
    return Reply(thought=str(data.get("thought") or ""), decision=decision, messages=msgs,
                 reaction=str(data.get("reaction") or "").strip(), later=later, actions=actions,
                 confidence=conf, uncertainty=uncertainty, expectation=expectation)


class Mind:
    def __init__(self, store, clock, world, llm, ident, platforms, search=None):
        self.store, self.clock, self.world, self.llm, self.ident = store, clock, world, llm, ident
        self.platforms = platforms          # {"telegram": Platform, "discord": Platform}
        self.search = search
        self.waiters, self.locks, self.addressed = {}, {}, {}
        self.careful, self.last_thought = set(), {}
        self.last_search_ts = 0.0
        self.tasks = set()
        self.commands = None                # ставит app.py
        self.memory = None                  # ставит app.py (memory.Keeper)
        self.panel = None                   # пульт, если запущен
        self.sim = None                     # симуляция жизни (sim.engine.LifeSim), ставит app.py
        self.initiative = None              # инициатива (initiative.Initiative), ставит app.py
        self.shown = {}                     # разговор → события, которые она видела в промпте
        self.recall = None                  # поиск по памяти (recall.Recall), ставит app.py
        self.senses = None                  # зрение и слух (senses.Senses), ставит app.py
        self.chess = None                   # шахматы на Lichess (chess.Chess), ставит app.py
        self.tricky = None                  # Tricky Towers (tricky.TrickyTowers), ставит app.py
        self.cognition = None               # когнитивная архитектура (cognition.CognitiveEngine), ставит app.py
        self.desktop = None                 # зрение рабочего стола (desktop.DesktopVision), ставит app.py
        self.shown_thoughts = {}            # разговор → id фоновых мыслей, показанных в рабочей памяти
        self._last_affect = {}              # разговор → сработавшие аффективные маркеры последнего хода
        self.last_route = {}                # разговор → метаданные DynamicContextRouter последнего промпта
        self._social_seen_msg = {}          # разговор → последний id сообщения, учтённый в SocialGraph
        self.sensing = {}                   # разговор → задачи «рассматривает/слушает вложение»
        self.listen_for = {}                # разговор → сколько секунд слушать голосовое

    # ---------- общее ----------
    @property
    def char(self):
        return self.world.character

    def now(self):
        return self.clock.time()

    def spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def lock(self, cid):
        return self.locks.setdefault(cid, asyncio.Lock())

    @property
    def fast(self):
        """Режим отладки: без пауз и сна. Переключается на ходу из пульта (/fast), иначе — FAST_MODE."""
        v = self.store.setting("fast")
        return config.FAST if v is None else v == "1"

    async def pause(self, a, b):
        await self.clock.sleep(0.02 if self.fast else random.uniform(a, b))

    def hour(self):
        n = self.clock.now()
        return n.hour + n.minute / 60

    def owner_instance(self):
        owner = self.ident.owner_id()
        return self.ident.instance_for(owner, create=False) if owner else None

    def asleep(self, iid=None):
        """Спит ли она (по симуляции жизни; без неё — по часам сна)."""
        if self.fast:
            return False
        iid = iid or self.owner_instance()
        if self.sim and iid:
            return self.sim.asleep(iid)
        return self.char.is_asleep(self.hour())

    def is_allowed(self, platform, ext_id):
        if platform == "minecraft":
            return not config.MC_ALLOWED or str(ext_id).lower() in config.MC_ALLOWED
        allowed = config.TG_ALLOWED if platform == "telegram" else config.DISCORD_ALLOWED
        return not allowed or str(ext_id) in allowed

    def is_admin(self, platform, ext_id):
        if platform == "minecraft":
            return str(ext_id).lower() in config.MC_ADMINS if config.MC_ADMINS else self.is_allowed(platform, ext_id)
        admins = config.TG_ADMINS if platform == "telegram" else config.DISCORD_ADMINS
        return str(ext_id) in admins if admins else self.is_allowed(platform, ext_id)

    def calls_her(self, text):
        low = (text or "").lower()
        return any(re.search(rf"(?<![а-яёa-z0-9]){re.escape(a)}(?![а-яёa-z0-9])", low)
                   for a in self.char.aliases)

    # ---------- память разговора ----------
    def conv_state(self, cid):
        return self.store.get_state("convs", cid)

    def patch_conv(self, cid, **kw):
        return self.store.patch_state("convs", cid, **kw)

    def recent(self, cid, limit=WINDOW):
        rows = self.store.all("SELECT * FROM messages WHERE conv_id=? ORDER BY id DESC LIMIT ?", cid, limit)
        return list(reversed(rows))

    @property
    def repeats(self):
        return Repeats(self.char.get("repeats"))

    def mine(self, cid):
        """Её последние сообщения в разговоре — для детектора повторов."""
        n = self.repeats.window
        return [m["content"] for m in self.recent(cid, n * 3) if m["role"] == "assistant"][-n:]

    def last_user_id(self, cid):
        return self.store.val("SELECT MAX(id) FROM messages WHERE conv_id=? AND role='user'", cid) or 0

    def add_message(self, cid, role, content, platform="", chat_ext="", ext_id=None, user_id=None, author=""):
        mid = self.store.run(
            "INSERT INTO messages(conv_id, platform, chat_ext, ext_id, role, user_id, author, content, ts) "
            "VALUES(?,?,?,?,?,?,?,?,?)", cid, platform, str(chat_ext), None if ext_id is None else str(ext_id),
            role, user_id, author, content, self.now())
        st = self.conv_state(cid)
        st["since_reflect"] = st.get("since_reflect", 0) + 1
        st["last_user_ts" if role == "user" else "last_bot_ts"] = self.now()
        self.store.set_state("convs", cid, st)
        return mid

    # ---------- отношение ----------
    def relation(self, iid, uid):
        row = self.store.one("SELECT * FROM relations WHERE instance_id=? AND user_id=?", iid, uid)
        if not row:
            self.store.run("INSERT INTO relations(instance_id, user_id, bond) VALUES(?,?,?)",
                           iid, uid, self.char.bond_start)
            row = self.store.one("SELECT * FROM relations WHERE instance_id=? AND user_id=?", iid, uid)
        return row

    def bond(self, conv):
        if conv["kind"] == "dm":
            return float(self.relation(conv["instance_id"], conv["user_id"])["bond"])
        return float(self.conv_state(conv["id"]).get("bond", self.char.bond_start))

    def add_bond(self, iid, uid, delta, reason):
        """Меняет отношение с дневным пределом на рост (bond.daily_cap) и пишет историю."""
        if not delta:
            return 0
        rel = self.relation(iid, uid)
        if delta > 0:
            cap = float(self.char.bond_cfg.get("daily_cap", 1e9))
            day_start = self.clock.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            today = self.store.val("SELECT COALESCE(SUM(delta),0) FROM bond_log WHERE instance_id=? AND "
                                   "user_id=? AND delta>0 AND ts>=?", iid, uid, day_start)
            delta = max(0.0, min(delta, cap - today))
            # чем ближе к 100, тем медленнее
            delta *= 1 - (float(rel["bond"]) / 100) ** 2 * float(self.char.bond_cfg.get("slowdown", 0))
        if abs(delta) < 1e-6:
            return 0
        new = min(100.0, max(0.0, float(rel["bond"]) + delta))
        self.store.run("UPDATE relations SET bond=? WHERE instance_id=? AND user_id=?", new, iid, uid)
        self.store.run("INSERT INTO bond_log(instance_id, user_id, delta, reason, ts) VALUES(?,?,?,?,?)",
                       iid, uid, new - float(rel["bond"]), reason, self.now())
        return new - float(rel["bond"])

    def passive_bond(self, conv, text, has_media):
        """Мелкие прибавки за то, что он пишет: сообщение, длинное, медиа (из карточки bond.passive)."""
        if conv["kind"] != "dm":
            return
        p = self.char.bond_cfg.get("passive") or {}
        st = self.conv_state(conv["id"])
        kinds = []
        if self.now() - st.get("passive_msg_ts", 0) > 20:
            kinds.append("message")
            self.patch_conv(conv["id"], passive_msg_ts=self.now())
        if len(text) > 200:
            kinds.append("long_message")
        if has_media:
            kinds.append("media")
        if self.now() - st.get("last_user_ts", self.now()) > 6 * 3600:
            kinds.append("return")
        for k in kinds:
            if p.get(k):
                self.add_bond(conv["instance_id"], conv["user_id"], float(p[k]), f"passive:{k}")

    # ---------- входящие ----------
    async def on_incoming(self, m):
        allowed = self.is_allowed(m.platform, m.user_id)
        admin = self.is_admin(m.platform, m.user_id)
        cmd, args = m.command
        if cmd:
            if self.commands and (allowed or admin):
                uid = self.ident.user_for(m.platform, m.user_id, m.user_name)
                await self.commands.handle(m, uid, cmd, args, admin=admin, allowed=allowed)
            return
        if m.chat_kind == "dm" and not allowed:
            log.info("%s: сообщение от постороннего %s, игнорирую", m.platform, m.user_id)
            return
        addressed = m.mentions_bot or m.reply_to_bot or self.calls_her(m.text)
        if m.chat_kind != "dm":
            existing = self.ident.find_chat(m.platform, m.chat_id)
            if not (existing and existing["enabled"]) and not (addressed and allowed):
                return
        uid = self.ident.user_for(m.platform, m.user_id, m.user_name)
        chat = self.ident.chat(m.platform, m.chat_id, m.chat_kind, m.chat_title, uid)
        cid = chat["conv_id"]
        conv = self.ident.conv(cid)
        if m.server and self.conv_state(cid).get("server") != m.server:
            self.patch_conv(cid, server=m.server)
        body = m.text or ""
        if m.media:
            body = " ".join(f"[{x}]" for x in m.media) + (f" {body}" if body else "")
        if m.reply_quote:
            body = f"{m.reply_quote} {body}"
        if m.chat_kind != "dm":
            body = f"{m.user_name or 'кто-то'}: {body}"
        log.info("%s %s%s: %s", m.platform, f"[{m.chat_title}] " if m.chat_kind != "dm" else "",
                 m.user_name, body[:200])
        self.passive_bond(conv, m.text or "", bool(m.media))
        if conv["kind"] == "dm":  # он ответил — её первое сообщение больше не «висит», план написать самой отменён
            self.patch_conv(cid, init_waiting=False, init_plan=None)
        mid = self.add_message(cid, "user", body, m.platform, m.chat_id, m.msg_id, uid, m.user_name)
        if m.attachments:
            t = self.spawn(self.sense(cid, mid, m))
            self.sensing.setdefault(cid, set()).add(t)
            t.add_done_callback(lambda t, c=cid: self.sensing.get(c, set()).discard(t))
        if self.chess:
            self.chess.sniff(cid, uid, m.text or "")
        if m.chat_kind != "dm" and addressed:
            self.addressed[cid] = m.msg_id
        old = self.waiters.get(cid)
        if old and not old.done():
            old.cancel()  # человек ещё пишет — ждём заново
        self.waiters[cid] = self.spawn(self._wait_then_reply(cid))

    # ---------- зрение и слух ----------
    async def sense(self, cid, mid, m):
        """Рассмотреть/послушать вложения и заменить пометки в переписке на то, что она поняла."""
        plat = self.platforms.get(m.platform)
        for att in m.attachments:
            doc_info = None
            if self.senses and plat:
                desc = await self.senses.perceive(plat, att)
                secs = self.senses.listen_time(att)
                if secs:
                    self.listen_for[cid] = max(self.listen_for.get(cid, 0), secs)
                if callable(getattr(self.senses, "pop_extracted_doc", None)):
                    doc_info = self.senses.pop_extracted_doc(att)
            else:
                desc = f"{att['label']} — ты не можешь это рассмотреть или послушать"
            row = self.store.one("SELECT content FROM messages WHERE id=?", mid)
            if row and f"[{att['label']}]" in row["content"]:
                self.store.run("UPDATE messages SET content=? WHERE id=?",
                               row["content"].replace(f"[{att['label']}]", f"[{desc}]", 1), mid)
            if (
                doc_info
                and self.cognition
                and getattr(self.cognition, "ingestion", None)
                and is_agi_enabled(self.store, "agi.ingestion")
            ):
                conv = self.ident.conv(cid)
                self.spawn(
                    self._run_ingest_bytes(
                        conv["instance_id"],
                        doc_info["data"],
                        doc_info["name"],
                        now=self.now(),
                    )
                )

    async def wait_senses(self, cid, timeout=150):
        tasks = [t for t in self.sensing.get(cid, set()) if not t.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)

    async def _wait_then_reply(self, cid):
        try:
            if self.fast:
                if not isinstance(self.clock, FakeClock):
                    await asyncio.sleep(1.5)
            else:
                conv = self.ident.conv(cid)
                k = self.char.tempo(self.bond(conv))["reply_speed"]
                if self.active(cid):
                    await self.pause(1.0 * k, 2.2 * k)
                else:
                    await self.pause(2.5 * k, 5 * k)
        except asyncio.CancelledError:
            return
        if self.waiters.get(cid) is asyncio.current_task():
            del self.waiters[cid]
        try:
            await self.wait_senses(cid)
            listen = self.listen_for.pop(cid, 0)
            if listen and not self.urgent(cid) and self.active(cid):
                await self.pause(listen * 0.7, listen)  # дослушивает голосовое
            if not self.urgent(cid) and not self.schedule_read(cid):
                return  # увидит позже — разбудит тик жизни
            async with self.lock(cid):
                await self.reply(cid)
        except Exception:
            log.exception("ошибка при ответе — сообщение перечитается само")

    def active(self, cid):
        return self.now() - self.conv_state(cid).get("last_bot_ts", 0) < ACTIVE_GAP

    def in_live_minecraft(self, cid) -> bool:
        chat = self.target_chat(cid)
        return bool(chat and chat["platform"] == "minecraft")

    def in_live_tricky(self) -> bool:
        return bool(self.tricky and self.tricky.online)

    def schedule_read(self, cid):
        """Когда она увидит сообщение — решает её жизнь. True — уже видит; False — увидит позже."""
        if self.fast or not self.sim or self.in_live_minecraft(cid) or self.in_live_tricky():
            return True
        st = self.conv_state(cid)
        now = self.now()
        if st.get("check_at"):
            return st["check_at"] <= now
        iid = self.ident.conv(cid)["instance_id"]
        self.sim.step(iid)
        at, reason, mode = self.sim.availability(iid, now)
        if at - now <= 90:
            return True
        self.patch_conv(cid, check_at=at, check_reason=reason, check_mode=mode)
        log.info("увидит через %s: %s", human_gap(at - now), reason or mode)
        return False

    def urgent(self, cid, st=None):
        st = st or self.conv_state(cid)
        fresh = self.store.all("SELECT content FROM messages WHERE conv_id=? AND role='user' AND id>? "
                               "ORDER BY id DESC LIMIT 10", cid, st.get("answered_id", 0))
        return any(URGENT_RE.search(r["content"]) for r in fresh)

    def _observe_group_social(self, iid, cid, prev_ans, now_ts):
        """Zero-LLM обновление SocialGraph по новым сообщениям в групповом чате (идемпотентно по id)."""
        if not self.cognition:
            return
        social_eng = getattr(self.cognition, "social", None)
        if social_eng is None or not is_agi_enabled(self.store, "agi.social_graph"):
            return
        since_id = max(int(prev_ans or 0), int(self._social_seen_msg.get(cid) or 0))
        fresh_rows = self.store.all(
            "SELECT id, user_id, author, content, ts FROM messages "
            "WHERE conv_id=? AND role='user' AND id>? ORDER BY id",
            cid, since_id,
        )
        if not fresh_rows:
            return
        prev_rows = self.store.all(
            "SELECT user_id, author FROM messages "
            "WHERE conv_id=? AND role='user' AND user_id IS NOT NULL AND id<=? "
            "ORDER BY id DESC LIMIT 16",
            cid, since_id,
        )
        recent_speakers = []
        name_to_uid = {}
        for pr in reversed(prev_rows):
            puid = int(pr["user_id"])
            if not recent_speakers or recent_speakers[-1] != puid:
                recent_speakers.append(puid)
            auth = str(pr.get("author") or "").strip().lower()
            if auth:
                name_to_uid[auth] = puid
        recent_speakers = recent_speakers[-4:]

        for row in fresh_rows:
            self._social_seen_msg[cid] = int(row["id"])
            raw_uid = row.get("user_id")
            if raw_uid is None:
                continue
            uid = int(raw_uid)
            uname = str(row.get("author") or "").strip()
            if uname:
                name_to_uid[uname.lower()] = uid
            content = str(row.get("content") or "")
            if uname and content.startswith(f"{uname}: "):
                content = content[len(uname) + 2:]
            reply_uid = None
            m_rep = re.match(r"^\(в ответ на ([^:«\)]+)", content)
            if m_rep:
                cand_name = m_rep.group(1).strip().lower()
                cand_uid = name_to_uid.get(cand_name)
                if cand_uid and cand_uid != uid:
                    reply_uid = cand_uid
            msg_ts = float(row.get("ts") or now_ts)
            social_eng.observe_group_message(
                iid, cid, uid, uname, content,
                reply_to_user_id=reply_uid,
                recent_speakers=recent_speakers[-4:],
                now=msg_ts,
            )
            if not recent_speakers or recent_speakers[-1] != uid:
                recent_speakers.append(uid)

    # ---------- ответ ----------
    async def reply(self, cid, woke=False, nudged=False, situation=None):
        """nudged — /nudge или «отвечу позже» подошло: читает сразу, даже если спит."""
        conv = self.ident.conv(cid)
        st = self.conv_state(cid)
        last_user = self.last_user_id(cid)
        if last_user <= st.get("answered_id", 0):
            return
        if any(not t.done() for t in self.sensing.get(cid, set())):
            return  # ещё рассматривает вложение — ответит, когда поймёт, что там
        urgent = self.urgent(cid, st)
        if not nudged and not urgent and st.get("later_until", 0) > self.now():
            return  # обещала ответить позже — сообщение подождёт
        if not nudged and not urgent and st.get("check_at") and st["check_at"] > self.now():
            return  # ещё не увидела: занята, нет связи или спит
        iid = conv["instance_id"]
        in_mc = self.in_live_minecraft(cid) or self.in_live_tricky()
        if self.sim and not urgent and not nudged and not self.fast and not in_mc:  # пока собиралась посмотреть — уснула или ушла в глушь
            self.sim.step(iid)
            at, reason, mode = self.sim.availability(iid, self.now())
            if mode in ("none", "asleep") and at > self.now() + 60:
                self.patch_conv(cid, check_at=at, check_reason=reason, check_mode=mode)
                log.info("%s — прочитает через %s", "уснула" if mode == "asleep" else "связь пропала", human_gap(at - self.now()))
                return
        seen_mode, seen_reason = st.get("check_mode"), st.get("check_reason")
        if st.get("check_at"):
            self.patch_conv(cid, check_at=None, check_reason=None, check_mode=None)
        sleeping = self.asleep(iid)
        if seen_mode == "asleep" or woke:
            woke = True
            situation = situation or prompts.WOKE_UP
        elif sleeping and (urgent or nudged):
            situation = situation or prompts.URGENT_WOKE
        elif seen_reason:
            situation = situation or prompts.SEEN_LATE.format(reason=seen_reason)
        addressed = None
        if conv["kind"] == "group":
            try:
                self._observe_group_social(iid, cid, st.get("answered_id", 0), self.now())
            except Exception:
                log.exception("social_graph: ошибка наблюдения за группой")
            addressed = self.addressed.pop(cid, None) or st.get("pending_addressed") or (True if nudged else None)
            chance = GROUP_CHANCE_ACTIVE if self.active(cid) else GROUP_CHANCE
            if not addressed and not urgent and random.random() > chance:
                self.patch_conv(cid, answered_id=last_user)  # просто читает
                if self.memory:
                    self.memory.maybe_reflect(cid)
                return
            chat = self.target_chat(cid)
            where = f" на сервере «{chat['server']}»" if chat and chat.get("server") else ""
            situation = prompts.GROUP.format(
                title=conv["title"] or "группа", where=where,
                why=prompts.GROUP_ADDRESSED if addressed else prompts.GROUP_FREE) + (
                f"\n{situation}" if situation else "")
            await self.pause(2, 10)
        # «увидела, открыла, прочитала»
        k = self.char.tempo(self.bond(conv))["reply_speed"]
        if urgent or nudged:
            await self.pause(1, 3)
        elif woke:
            await self.pause(1 * k, 4 * k)
        elif self.active(cid):
            await self.pause(0.5 * k, 2 * k)
        else:
            await self.pause(2 * k, 8 * k)

        (self.careful.add if urgent else self.careful.discard)(cid)
        last_user = self.last_user_id(cid)
        if self.cognition:
            prev_ans = st.get("answered_id", 0)
            fresh_rows = self.store.all(
                "SELECT id, user_id, author, content, ts FROM messages WHERE conv_id=? AND role='user' AND id>? ORDER BY id",
                cid, prev_ans,
            )
            user_texts = [r["content"] for r in fresh_rows if r.get("content")]
            now_ts = self.now()
            if conv["kind"] == "group":
                try:
                    self._observe_group_social(iid, cid, prev_ans, now_ts)
                except Exception:
                    log.exception("social_graph: ошибка наблюдения за группой")
            if user_texts:
                if getattr(self.cognition, "metacog", None):
                    try:
                        self.cognition.metacog.evaluate_turn_outcome(iid, cid, user_texts, now_ts)
                    except Exception:
                        log.exception("метакогниция: ошибка оценки исхода хода")
                if (
                    conv["kind"] == "dm"
                    and conv.get("user_id")
                    and getattr(self.cognition, "tom", None)
                    and is_agi_enabled(self.store, "agi.tom")
                ):
                    try:
                        self.cognition.tom.observe_user_messages(iid, conv["user_id"], user_texts, now_ts)
                    except Exception:
                        log.exception("theory of mind: ошибка наблюдения за сообщениями")
                affect_eng = getattr(self.cognition, "affect", None)
                if affect_eng is not None and is_agi_enabled(self.store, "agi.affect"):
                    try:
                        joined_user_text = "\n".join(user_texts)
                        triggered_affect = affect_eng.react_to_text(iid, joined_user_text, sim=self.sim, now=now_ts)
                        self._last_affect[cid] = triggered_affect or []
                    except Exception:
                        self._last_affect[cid] = []
                        log.exception("аффективная память: ошибка реакции на текст")
                else:
                    self._last_affect[cid] = []
            else:
                self._last_affect[cid] = []
        history = self.recent(cid)
        rep = await self.think(cid, history, situation)
        st = self.conv_state(cid)
        if rep is None:  # модель не ответила — сообщение остаётся неотвеченным
            n = st.get("retry_n", 0)
            wait = 20 if urgent else min(60 * 2 ** n, 1800)
            self.patch_conv(cid, retry_n=n + 1, retry_at=self.now() + wait)
            log.warning("ответит позже, через ~%s (попытка %d)", human_gap(wait), n + 1)
            return
        prev_answered = st.get("answered_id", 0)
        if rep.decision == "later":
            self.patch_conv(cid, pending=0, retry_n=0, retry_at=None)  # прочитала, ответ — позже
        else:
                self.patch_conv(cid, answered_id=last_user, pending=0, pending_addressed=None,
                            retry_n=0, retry_at=None, later_until=0)
        default_reply = None
        latest = self.recent(cid, 1)
        if conv["kind"] == "group" and isinstance(addressed, str) and latest and latest[0]["ext_id"] != addressed:
            default_reply = addressed  # к ней обратились, а после этого писали другие
        elif self.last_user_id(cid) > last_user:  # пока думала, пришло новое
            default_reply = next((m["ext_id"] for m in history if m["id"] == last_user), None)
        react_to = next((m["ext_id"] for m in reversed(history) if m["role"] == "user" and m["ext_id"]), None)
        result = await self.act(cid, rep, default_reply=default_reply, react_to=react_to)
        if result == "sent" and self.sim:
            self.sim.begin_chat(iid, self.now())
        if result == "sent" and self.shown.get(cid):  # что было у неё перед глазами в разговоре — уже не новость
            self.store.run(f"UPDATE events SET told=2 WHERE told=0 AND id IN ({','.join('?' * len(self.shown[cid]))})",
                           *self.shown[cid])
        if result == "sent" and self.cognition and self.shown_thoughts.get(cid):
            try:
                self.cognition.mark_thoughts_seen(iid, self.shown_thoughts[cid])
            except Exception:
                log.exception("не удалось отметить показанные мысли")
        if result == "failed":  # платформа не приняла ни одного сообщения — ответит ещё раз позже
            n = self.conv_state(cid).get("retry_n", 0)
            self.patch_conv(cid, answered_id=prev_answered, retry_n=n + 1,
                            retry_at=self.now() + min(60 * 2 ** n, 1800))
            log.warning("ответ не доставлен — попробует снова через %s", human_gap(min(60 * 2 ** n, 1800)))
        if self.memory:
            self.memory.maybe_reflect(cid)

    async def speak(self, cid, situation, style=None):
        """Написать в разговор по своему поводу (обещание, «освободилась», позже — инициатива).

        Если в переписке, которую она видела, есть его неотвеченные сообщения (пришли, пока она собиралась
        писать), её сообщение — это уже ответ на них: они отмечаются отвеченными (иначе ответила бы дважды),
        а rep.answered_user = True — инициатива не засчитывается."""
        async with self.lock(cid):
            history = self.recent(cid)
            answered = self.conv_state(cid).get("answered_id", 0)
            unanswered = [m["id"] for m in history if m["role"] == "user" and m["id"] > answered]
            rep = await self.think(cid, history, situation, style=style)
            if rep:
                rep.answered_user = bool(unanswered)
                result = await self.act(cid, rep)
                if result == "sent" and unanswered:
                    self.patch_conv(cid, answered_id=max(unanswered), pending=0, check_at=None,
                                    check_reason=None, check_mode=None)
                if result == "sent" and self.sim:
                    self.sim.begin_chat(self.ident.conv(cid)["instance_id"], self.now(), minutes=random.uniform(3, 6))
                if result == "sent" and self.cognition and self.shown_thoughts.get(cid):
                    try:
                        self.cognition.mark_thoughts_seen(self.ident.conv(cid)["instance_id"], self.shown_thoughts[cid])
                    except Exception:
                        log.exception("не удалось отметить показанные мысли")
            return rep

    # ---------- размышление ----------
    def choose_style(self, history, talk=1.0):
        tail = []
        for m in reversed(history):
            if m["role"] != "user":
                break
            tail.append(m["content"])
        if any(URGENT_RE.search(t) for t in tail):
            return "urgent", 3, prompts.URGENT_HINT
        last = re.sub(r"^[^:]{1,40}:\s", "", tail[0]) if tail else ""
        bare = re.sub(r"^(\(.*?\)\s*)+", "", last).strip().lower().rstrip(".!")
        if bare in CLOSERS and random.random() < min(0.75 / max(talk, 0.3), 0.95):
            return "closing", 1, prompts.CLOSING_HINT
        n, weights = len(last), []
        for tag, w, _, _ in prompts.STYLES:
            if n > 150 and tag in ("long", "two", "mixed"):
                w *= 2
            elif n > 150 and tag == "micro":
                w *= 0.5
            elif n <= 12 and tag == "micro":
                w *= 1.5
            elif n <= 12 and tag in ("long", "burst", "mixed"):
                w *= 0.4
            w *= talk if tag in ("two", "burst", "mixed", "long") else 1 / max(talk, 0.3)
            weights.append(w)
        tag, _, max_parts, hint = random.choices(prompts.STYLES, weights=weights)[0]
        return tag, max_parts, hint

    async def think(self, cid, history, situation=None, style=None, is_followup=False):
        self.world.refresh()
        conv = self.ident.conv(cid)
        bond = self.bond(conv)
        tag, max_parts, hint = style or self.choose_style(history, self.char.tempo(bond)["talk"])
        react_chance = float(self.char.get("react_chance", 0) or 0)
        if conv["kind"] == "dm" and situation is None and random.random() < react_chance:
            hint += " И в этот раз поставь реакцию на его сообщение, если она хоть немного к месту."
        q_vec = None
        if self.recall and callable(getattr(self.recall, "embed_query", None)):
            try:
                q_str = self.recent_query(history)
                if q_str:
                    q_vec = await self.recall.embed_query(q_str)
            except Exception:
                log.exception("embed_query не удался")
                q_vec = None
        s2_block = ""
        if (
            self.cognition
            and getattr(self.cognition, "deliberation", None)
            and not is_followup
            and tag != "urgent"
            and is_agi_enabled(self.store, "agi.system2")
        ):
            try:
                now_s2 = self.now()
                rctx = self._cognition_route_inputs(conv, history, situation, now_s2)
                delib = self.cognition.deliberation
                ep_conflicts = []
                ep_eng = getattr(self.cognition, "epistemic", None)
                if ep_eng is not None and rctx["route_text"] and len(rctx["route_text"]) >= 10 and is_agi_enabled(self.store, "agi.epistemic"):
                    try:
                        ep_conflicts = ep_eng.detect_conflicts(conv["instance_id"], rctx["route_text"], limit=2)
                    except Exception:
                        ep_conflicts = []
                has_conf = bool(rctx["has_conflict"] or ep_conflicts)
                s2_query = rctx["route_text"] or self.recent_query(history)
                if delib.should_deliberate(
                    s2_query,
                    mode=rctx["mode"],
                    tom=rctx["tom_model"],
                    tom_mood=rctx["route_tom_mood"],
                    conflicts=ep_conflicts,
                    has_conflict=has_conf,
                    is_group=rctx["is_group"],
                    mood_v=rctx["mood_v"],
                ):
                    bel_store = getattr(self.cognition, "beliefs", None)
                    bel_top = bel_store.top_for(conv["instance_id"], limit=5) if bel_store is not None else []
                    aff_hint = ""
                    if rctx["triggered_affect"]:
                        aff_hint = "; ".join(
                            f"{m.get('label', '')} (v={float(m.get('valence') or 0.0):+.2f})"
                            for m in rctx["triggered_affect"][:3]
                            if isinstance(m, dict)
                        )
                    s2_res = await delib.deliberate(
                        conv["instance_id"],
                        self,
                        situation=situation or "",
                        user_text=s2_query,
                        tom=rctx["tom_model"],
                        beliefs=bel_top,
                        conflicts=ep_conflicts,
                        affect=aff_hint,
                        now=now_s2,
                    )
                    if s2_res:
                        s2_block = delib.render_prompt(s2_res, max_chars=320)
                        log.info("System 2 разбор #%s: %s", conv["instance_id"], str(s2_res.get("synthesis") or "")[:140])
            except Exception:
                log.exception("System 2 deliberation: ошибка обдумывания")
                s2_block = ""
        msgs = [{"role": "system", "content": self.system_prompt(conv, history, situation, hint, q_vec=q_vec, s2_block=s2_block)}]
        # метки [м1]… у последних сообщений собеседника — чтобы можно было ответить на конкретное
        marked = [m for m in history if m["role"] == "user" and m["ext_id"]][-8:]
        refs, labels = {}, {}
        for k, m in enumerate(marked, 1):
            refs[f"м{k}"] = m["ext_id"]
            labels[m["id"]] = k
        prev_ts = None
        st_answered = self.conv_state(cid).get("answered_id", 0)
        _plat_ru = {"telegram": "Telegram", "discord": "Discord", "minecraft": "Minecraft"}
        target = self.target_chat(cid)
        cur_plat = target["platform"] if target else ""
        used_plats = {m.get("platform") or "" for m in history if m.get("role") == "user" and m.get("platform")}
        show_plat = len(used_plats) > 1
        for m in history:
            content = m["content"]
            gap = m["ts"] - prev_ts if prev_ts else 0
            waited = self.now() - m["ts"]
            hm = f"{self.clock.local(m['ts']):%H:%M}"
            if m["role"] == "user" and gap > 3 * 3600:
                content = f"(прошло {human_gap(gap)}, {hm}) {content}"
            elif m["role"] == "user" and m["id"] > st_answered and waited > 20 * 60:  # ждало её — видно, когда пришло
                content = f"(пришло в {hm}{f', через {human_gap(gap)} после прошлого' if gap > 10 * 60 else ''}) {content}"
            elif m["role"] == "user" and gap > 10 * 60:
                content = f"(через {human_gap(gap)}, {hm}) {content}"
            if m["role"] == "user":
                away = self.away_note(conv["instance_id"], m["ts"])
                if away:
                    content = f"({away}) {content}"
                mp = m.get("platform") or ""
                if mp in _plat_ru and (show_plat or (cur_plat and mp != cur_plat)):
                    content = f"[в {_plat_ru[mp]}] {content}"
            if m["id"] in labels:
                content = f"[м{labels[m['id']]}] {content}"
            prev_ts = m["ts"]
            role = "user" if m["role"] == "user" else "assistant"
            if msgs[-1]["role"] == role:
                msgs[-1]["content"] += ("\n\n" if role == "assistant" else "\n") + content
            else:
                msgs.append({"role": role, "content": content})
        if msgs[-1]["role"] != "user":
            has_unanswered = any(m["role"] == "user" and m["id"] > st_answered for m in history)
            if situation:
                tail_note = "(служебно: собеседник пока молчит — действуй по блоку «СЕЙЧАС»)"
            elif has_unanswered:
                tail_note = "(служебно: выше в истории есть неотвеченное сообщение собеседника — ответь на него, паузы не было)"
            else:
                tail_note = "(собеседник открыл чат)"
            msgs.append({"role": "user", "content": tail_note})
        call_msgs = msgs
        if any(m["role"] == "assistant" for m in msgs):
            call_msgs = msgs[:-1] + [dict(msgs[-1], content=msgs[-1]["content"] + "\n" + prompts.JSON_TAIL)]
        try:
            raw = await self.llm.chat("chat", call_msgs, max_tokens=1100, json_mode=True)
        except Exception as e:
            log.warning("модель не ответила: %s", str(e)[:300])
            return None
        if parse_json(raw) is None:  # не JSON или сломанный — просим ещё раз, один раз
            log.warning("модель ответила не JSON — прошу ещё раз: %r", (raw or "")[:150])
            try:
                retry_msgs = msgs[:-1] + [dict(
                    msgs[-1],
                    content=msgs[-1]["content"] + "\n\n" + prompts.JSON_REFORMAT.format(draft=(raw or "")[:1500]),
                )]
                raw2 = await self.llm.chat("chat", retry_msgs, max_tokens=1100, json_mode=True)
                if parse_json(raw2) is not None:
                    raw = raw2
            except Exception as e:
                log.warning("повтор не удался: %s", str(e)[:200])
            if parse_json(raw) is None:
                log.warning("так и не JSON — беру тексты как есть")
        rep = parse_reply(raw)
        fake = self.fake_links(cid, rep)
        if fake:  # выдумала ссылку на партию — переписать один раз: ссылку даёт только действие chess
            log.warning("выдуманная ссылка в черновике (%s) — прошу переписать", ", ".join(fake))
            retry = [dict(msgs[0], content=msgs[0]["content"] + prompts.FAKE_LINK.format(
                draft=" / ".join(t for t, _ in rep.messages)[:600]))] + msgs[1:]
            try:
                rep2 = parse_reply(await self.llm.chat("chat", retry, max_tokens=1100, json_mode=True))
                if rep2.decision != "reply" or rep2.messages:
                    rep = rep2
            except Exception as e:
                log.warning("переписать не удалось: %s", str(e)[:200])
        if tag != "urgent":
            rep = await self.unrepeat(cid, msgs, rep)
        rep.refs, rep.max_parts = refs, max_parts
        self.last_thought[cid] = rep.thought
        if self.cognition and getattr(self.cognition, "metacog", None):
            try:
                self.cognition.metacog.record_dialogue_thought(conv["instance_id"], cid, rep, self.now())
            except Exception:
                log.exception("метакогниция: ошибка записи мысли диалога")
        log.info("решение (%s → %s)%s", tag, rep.decision, f": {rep.thought}" if rep.thought else "")
        await self.show_thought(cid, rep)
        return rep

    def away_note(self, iid, ts):
        """Пометка у его сообщения, если оно пришло, пока она спала или была без связи: тогда она его не видела.
        (7 ноября: на «я в три ночи написал» ответила «я всё равно не сплю», хотя в 2:14 спала на зарядке.)"""
        if not self.sim or not hasattr(self.sim, "doing_at") or self.now() - ts < 5 * 60:
            return ""
        d = self.sim.doing_at(iid, ts)
        if not d:
            return ""
        hm = f"{self.clock.local(ts):%H:%M}"
        if d["id"] == "sleep":
            return f"пришло в {hm} — ты тогда спала на зарядке"
        if self.sim.signal(d["place"]) == "none":
            return f"пришло в {hm} — ты тогда была без связи"
        return ""

    async def unrepeat(self, cid, msgs, rep):
        """Детектор повторов: черновик с повторами переписывается один раз; дубли среди частей выбрасываются."""
        if rep.decision != "reply" or not rep.messages:
            return rep
        R, mine = self.repeats, self.mine(cid)
        found = R.check([t for t, _ in rep.messages], mine)
        if not found:
            return rep
        issues = [x for _, iss in found for x in iss]
        log.info("повторы в черновике: %s", "; ".join(issues))
        st = self.conv_state(cid)
        self.patch_conv(cid, rep_caught=st.get("rep_caught", 0) + 1, rep_last=issues[:4], rep_ts=self.now())
        retry = [dict(msgs[0], content=msgs[0]["content"] + prompts.REPEAT_RETRY.format(
            issues="\n".join(f"- {x}" for x in issues[:6]),
            draft=" / ".join(t for t, _ in rep.messages)[:600]))] + msgs[1:]
        try:
            raw = await self.llm.chat("chat", retry, max_tokens=1100, json_mode=True)
        except Exception as e:
            log.warning("перегенерация не удалась: %s", str(e)[:200])
            raw = None
        if raw:
            rep2 = parse_reply(raw)
            if rep2.decision == "reply" and rep2.messages:
                found2 = R.check([t for t, _ in rep2.messages], mine)
                if sum(len(i) for _, i in found2) <= sum(len(i) for _, i in found):
                    log.info("переписала%s", f", осталось: {'; '.join(x for _, i in found2 for x in i)}" if found2 else " без повторов")
                    rep, found = rep2, found2
        dups = {i for i, iss in found if R.is_dup(iss)}
        if dups and len(dups) < len(rep.messages):
            rep.messages = [m for i, m in enumerate(rep.messages) if i not in dups]
            log.info("выбросила повторяющиеся части: %d", len(dups))
        return rep

    async def show_thought(self, cid, rep):
        if not self.conv_state(cid).get("show_thoughts"):
            return
        chat = self.target_chat(cid)
        if not chat:
            return
        extra = {"silent": " → молчит", "react": f" → реакция {rep.reaction}",
                 "later": f" → ответит позже ({rep.later.get('minutes', '?')} мин)"}.get(rep.decision, "")
        acts = ", ".join(a.get("type", "") for a in rep.actions)
        try:
            await self.platforms[chat["platform"]].send(
                chat["ext_id"], f"💭 {rep.thought or '(без мысли)'}{extra}" + (f" · {acts}" if acts else ""))
        except Exception:
            log.exception("мысль не показалась")

    # ---------- контекст ----------
    def timing(self, conv, history):
        if not history:
            return ""
        now, is_group, lines = self.now(), conv["kind"] == "group", []
        i = len(history) - 1
        while i > 0 and history[i]["ts"] - history[i - 1]["ts"] < SESSION_GAP:
            i -= 1
        session = history[i:]
        if len(session) >= 3:
            lines.append(f"Текущий разговор идёт {human_gap(now - session[0]['ts'])}, в нём {len(session)} "
                         f"{plural(len(session), 'сообщение', 'сообщения', 'сообщений')}.")
        if i > 0:
            lines.append(f"Перед этим разговором была пауза {human_gap(session[0]['ts'] - history[i - 1]['ts'])}.")
        if not is_group:
            delays = [b["ts"] - a["ts"] for a, b in zip(session, session[1:])
                      if a["role"] == "assistant" and b["role"] == "user"]
            if delays:
                d = sorted(delays)[len(delays) // 2]
                pace = ("очень быстро, вы оба в чате" if d < 45 else "быстро" if d < 180
                        else "с паузами" if d < 900 else "редко, с большими паузами")
                lines.append(f"Собеседник отвечает {pace} (обычно через {human_gap(d)}).")
        tail = []
        for m in reversed(history):
            if m["role"] != "user":
                break
            tail.append(m)
        if tail:
            s = f"Последнее сообщение {'в чате' if is_group else 'собеседника'} пришло {ago(now - tail[0]['ts'])}"
            if len(tail) > 1:
                s += f"; подряд их {len(tail)} за {human_gap(tail[0]['ts'] - tail[-1]['ts'])}"
            prev_bot = next((m for m in reversed(history[:len(history) - len(tail)]) if m["role"] == "assistant"), None)
            if prev_bot and not is_group:
                s += f"; ответ на твоё сообщение пришёл через {human_gap(tail[-1]['ts'] - prev_bot['ts'])}"
            lines.append(s + ".")
        else:
            last = history[-1]
            lines.append(f"Последней писала ты, {ago(now - last['ts'])}; тебе пока не ответили.")
        return prompts.SITUATION_HEAD + "\n" + "\n".join(f"- {x}" for x in lines)

    def day_block(self, iid=None):
        """Коротко, чем она сейчас занята (для /status и пульта)."""
        iid = iid or self.owner_instance()
        if self.sim and iid:
            s = self.sim.snapshot(iid)
            if s["chatting"] and s["act"] != "chat":
                return f"переписывается (отложила: {s['act_name']}) · {s['place_name']}"
            return f"{s['act_name']} · {s['place_name']}"
        return self.day_sketch()

    def day_sketch(self):
        """Каркас дня из day.yaml — запасной вариант без симуляции."""
        now = self.clock.now()
        days = (self.world["world"].get("calendar") or {}).get("day_types") or {}
        wd = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][now.weekday()]
        day_type = next((k for k, v in days.items() if wd in v), "studio_on")
        h = now.hour + now.minute / 60
        if h < 5:
            h += 24
        names = {a["id"]: a.get("name", a["id"]) for a in self.world["activities"].get("activities", [])}
        for b in (self.world["day"].get("blocks") or {}).get(day_type, []):
            lo, hi = b.get("hours", [0, 0])
            if lo <= h < hi:
                top = sorted((b.get("boost") or {}).items(), key=lambda kv: -kv[1])[:4]
                acts = ", ".join(names.get(a, a) for a, _ in top)
                return f"сейчас {b.get('name', '')}; в это время ты обычно: {acts}"
        return ""

    def life_lines(self, conv):
        iid = conv["instance_id"]
        if self.sim:
            self.sim.step(iid)
            lines = self.sim.describe(iid)
        else:
            lines = ["ты спишь на ночной зарядке"] if self.asleep() else [self.day_sketch()]
        ev = self.store.all("SELECT id, ts, text, data, source, significance, told FROM events WHERE instance_id=? "
                            "AND ts>? AND (significance>=2 OR source!='sim') ORDER BY ts DESC LIMIT 14",
                            iid, self.now() - 2 * 86400)
        self.shown[conv["id"]] = [e["id"] for e in ev if e["source"] == "sim" and not e["told"]]
        if ev:
            rows = []
            for e in reversed(ev):
                low = '"tell": "low"' in (e["data"] or "")
                rows.append(f"  [{self.clock.local(e['ts']):%d.%m %H:%M}] {e['text']}" + (" (об этом — неохотно)" if low else ""))
            lines.append("журнал — что с тобой было (это правда, не противоречь):\n" + "\n".join(rows))
        return [x for x in lines if x]

    @staticmethod
    def recent_query(history):
        """О чём сейчас разговор: последние реплики собеседника (для поиска по памяти)."""
        texts = [m["content"] for m in history if m["role"] == "user"][-3:]
        texts += [m["content"] for m in history if m["role"] == "assistant"][-1:]
        return " ".join(texts)[-600:]

    def memory_blocks(self, iid, cid, uid, query, history, q_vec=None):
        """Память о нём для промпта: важное + по теме + свежее; его дела; общее; что ты о себе говорила; вспомнилось."""
        out = []
        now = self.now()
        if self.recall:
            facts = self.recall.facts(iid, uid, query, limit=30, q_vec=q_vec)
            selfs = self.recall.facts(iid, None, query, limit=12, kinds=["self"], core_min=6, q_vec=q_vec)
        else:
            facts = self.store.all("SELECT * FROM facts WHERE instance_id=? AND about=? AND replaced_by IS NULL "
                                   "ORDER BY id DESC LIMIT 40", iid, uid)
            selfs = []
        about = [f for f in facts if f.get("kind") not in ("shared", "self")]
        shared = [f for f in facts if f.get("kind") == "shared"]
        if about:
            out.append("Что ты знаешь о собеседнике:\n" + "\n".join(
                f"- {f['text']}" + (" (важно)" if (f.get("importance") or 0) >= 4 else "") for f in about))
        if shared:
            out.append("Ваше общее — свои шутки, словечки, что делали вместе:\n" + "\n".join(f"- {f['text']}" for f in shared))
        if selfs:
            out.append("Что ты уже говорила ему о себе (держись этого, не противоречь):\n" + "\n".join(f"- {f['text']}" for f in selfs))
        used = [f["id"] for f in facts + selfs]
        if used:
            self.store.run(f"UPDATE facts SET used=? WHERE id IN ({','.join('?' * len(used))})", now, *used)
        loops = self.store.all("SELECT * FROM loops WHERE instance_id=? AND user_id=? AND status IN ('open','asked') "
                               "AND due < ? ORDER BY due LIMIT 8", iid, uid, now + 7 * 86400)
        if loops:
            rows = []
            for x in loops:
                when = self.clock.local(x["due"])
                if x["status"] == "asked":
                    state = "ты уже спрашивала — если он ответил, не переспрашивай"
                elif x["due"] <= now:
                    state = f"пора спросить: {x['ask']}"
                else:
                    state = f"спросить потом ({when:%d.%m}, после {when:%H:%M}): {x['ask']}"
                rows.append(f"- {x['text']} — {state}")
            out.append("Его дела, о которых ты помнишь:\n" + "\n".join(rows))
        if self.recall and query:
            first = min((m["ts"] for m in history), default=now)
            old = self.recall.old_messages(cid, query, first, limit=3, q_vec=q_vec)
            if old:
                out.append("Вспомнилось из ваших прошлых разговоров (к теме):\n" + "\n".join(
                    f"- [{self.clock.local(m['ts']):%d.%m}] {'ты' if m['role'] == 'assistant' else 'он'}: {m['content'][:200]}"
                    for m in sorted(old, key=lambda m: m["id"])))
            evs = self.recall.old_events(iid, query, now - 2 * 86400, limit=3, q_vec=q_vec)
            if evs:
                out.append("Вспомнилось из твоей жизни (к теме, это было):\n" + "\n".join(
                    f"- [{self.clock.local(e['ts']):%d.%m}] {e['text']}" for e in sorted(evs, key=lambda e: e["ts"])))
        return out

    def _cognition_route_inputs(self, conv, history, situation, now):
        """Собрать входные сигналы маршрутизации (режим, ToM, конфликт, игра, настроение)."""
        cid, iid = conv["id"], conv["instance_id"]
        is_group = conv["kind"] == "group"
        if is_group:
            last_u = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
            route_text = (last_u or situation or "")[-500:]
        else:
            tail_u = []
            for m in reversed(history):
                if m["role"] != "user":
                    break
                tail_u.append(m["content"])
                if len(tail_u) >= 3:
                    break
            if tail_u:
                route_text = "\n".join(reversed(tail_u))[-500:]
            else:
                last_u = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
                route_text = (last_u or situation or "")[-500:]

        tom_eng = getattr(self.cognition, "tom", None) if self.cognition else None
        tom_model = None
        route_tom_mood = "neutral"
        if (
            not is_group
            and conv.get("user_id")
            and tom_eng is not None
            and is_agi_enabled(self.store, "agi.tom")
        ):
            try:
                tom_model = tom_eng.get(iid, conv["user_id"], now=now)
                if isinstance(tom_model, dict) and float(tom_model.get("mood_confidence") or 0.0) >= 0.35:
                    route_tom_mood = str(tom_model.get("inferred_mood") or "neutral")
            except Exception:
                tom_model = None

        mc_plat = self.platforms.get("minecraft")
        active_game = ""
        if self.chess and self.chess.ready and self.chess.status_text(cid):
            active_game = "chess"
        elif mc_plat and (mc_plat.is_active_play() if callable(getattr(mc_plat, "is_active_play", None)) else getattr(mc_plat, "in_world", False)):
            active_game = "minecraft"
        elif self.tricky and self.tricky.online:
            active_game = "tricky"

        triggered_affect = self._last_affect.get(cid)
        has_conflict = bool(
            triggered_affect
            and any(float(m.get("valence") or 0.0) <= -0.45 for m in triggered_affect if isinstance(m, dict))
        )

        mood_v = 0.0
        if self.sim:
            try:
                mood_v = float((self.sim.get(iid).get("mood") or {}).get("v", 0.0))
            except Exception:
                mood_v = 0.0

        router = getattr(self.cognition, "router", None) if self.cognition else None
        if router is not None and callable(getattr(router, "classify", None)) and callable(getattr(router, "assemble", None)):
            mode = router.classify(
                route_text,
                is_group=is_group,
                tom_mood=route_tom_mood,
                active_game=active_game,
                has_conflict=has_conflict,
            )
            alloc = router.allocate(mode) if callable(getattr(router, "allocate", None)) else {}
        else:
            mode = "group" if is_group else "technical"
            alloc = {}

        return {
            "is_group": is_group,
            "route_text": route_text,
            "tom_eng": tom_eng,
            "tom_model": tom_model,
            "route_tom_mood": route_tom_mood,
            "active_game": active_game,
            "triggered_affect": triggered_affect,
            "has_conflict": has_conflict,
            "mood_v": mood_v,
            "router": router,
            "mode": mode,
            "alloc": alloc,
        }

    def system_prompt(self, conv, history, situation, hint, q_vec=None, s2_block=""):
        cid, iid = conv["id"], conv["instance_id"]
        st = self.conv_state(cid)
        bond = self.bond(conv)
        query = self.recent_query(history)
        parts = [self.char.describe(), prompts.RULES.format(name=self.char.name)]
        stage = self.char.stage(bond)
        if stage:
            block = prompts.STAGE.format(name=stage.get("name", ""), prompt=stage.get("prompt", "").strip())
            if stage.get("examples"):
                block += "\nКак ты пишешь сейчас (стиль, не копируй дословно):\n" + "\n".join(
                    f"— {e}" for e in stage["examples"])
            parts.append(block)
        if conv["kind"] == "dm":
            rel = self.relation(iid, conv["user_id"])
            people = [p["text"] for p in self.store.all(
                "SELECT text FROM people WHERE instance_id=? AND user_id=? AND text!=''", iid, conv["user_id"])]
            if people:
                parts.append("Твоё впечатление о собеседнике: " + " ".join(people))
            parts += self.memory_blocks(iid, cid, conv["user_id"], query, history, q_vec=q_vec)
            if rel.get("nickname"):
                parts.append(f"Он дал тебе имя: «{rel['nickname']}». Тебе оно нравится — это твоё имя для него; "
                             "иногда откликаешься на него.")
            told = (self.store.get_state("instances", iid).get("story_told") or {}).get(str(conv["user_id"]), [])
            beats = {b["id"]: b for b in self.char.story_beats}
            if told:
                parts.append("Что ты уже рассказала ему о себе (он это знает):\n" + "\n".join(
                    f"- {beats[t].get('summary', '')}" for t in told if t in beats))
            if situation is None and self.initiative:
                beat = self.initiative.ripe_beat(iid, conv, self.now())
                if beat:
                    parts.append(prompts.STORY_RIPE.format(id=beat["id"], text=beat.get("text") or beat.get("summary", "")))
        else:
            speakers = {m["user_id"] for m in history if m["role"] == "user" and m["user_id"]}
            lines = []
            for uid in speakers:
                p = self.store.one("SELECT text FROM people WHERE instance_id=? AND user_id=? AND scope='public'",
                                   iid, uid)
                if p and p["text"]:
                    lines.append(f"- {self.ident.name(uid)}: {p['text']}")
            if lines:
                parts.append("Кто есть кто в этом чате (твоё впечатление):\n" + "\n".join(lines))
            facts = []
            for uid in speakers:
                facts += [(self.ident.name(uid), f) for f in self.recall.facts(iid, uid, query, limit=8, q_vec=q_vec)] if self.recall else []
            facts += [("", f) for f in self.store.all(
                "SELECT text FROM facts WHERE instance_id=? AND source=? AND about IS NULL AND kind!='self' AND "
                "replaced_by IS NULL ORDER BY id DESC LIMIT 15", iid, f"conv:{cid}")]
            if facts:
                parts.append("Что ты знаешь об участниках:\n" + "\n".join(
                    f"- {who + ': ' if who else ''}{f['text']}" for who, f in facts))
        if self.chess and self.chess.ready:
            parts.append(prompts.CHESS_RULES)
            chess_now = self.chess.status_text(cid)
            if chess_now:
                parts.append(chess_now)
        mc_plat = self.platforms.get("minecraft")
        if mc_plat and getattr(mc_plat, "in_world", False):
            mc_block = mc_plat.prompt_block()
            if mc_block:
                parts.append(mc_block)
        if self.tricky and self.tricky.online:
            tr_txt = self.tricky.status_text()
            if tr_txt:
                parts.append(prompts.TRICKY_RULES.format(state=tr_txt))
        if st.get("summary"):
            parts.append("Что было раньше в ваших разговорах:\n" + st["summary"])
        notes = self.store.all("SELECT day, text FROM diary WHERE instance_id=? AND conv_id=? AND kind='note' "
                               "ORDER BY id DESC LIMIT 12", iid, cid)
        if notes:
            parts.append("Твои заметки «не забыть»:\n" + "\n".join(f"[{n['day']}] {n['text']}" for n in reversed(notes)))
        days = self.store.all("SELECT day, text FROM diary WHERE instance_id=? AND kind='day' ORDER BY id DESC LIMIT 3", iid)
        if days:
            parts.append("Твой дневник, последние записи:\n" + "\n".join(f"[{d['day']}] {d['text']}" for d in reversed(days)))
        parts.append(prompts.NOW.format(date=date_line(self.clock.now())))
        life = self.life_lines(conv)
        if life:
            parts.append(prompts.LIFE.format(lines="\n".join(f"- {x}" for x in life)))
        self.shown_thoughts[cid] = []
        if self.cognition:
            now = self.now()
            rctx = self._cognition_route_inputs(conv, history, situation, now)
            is_group = rctx["is_group"]
            route_text = rctx["route_text"]
            tom_eng = rctx["tom_eng"]
            tom_model = rctx["tom_model"]
            active_game = rctx["active_game"]
            triggered_affect = rctx["triggered_affect"]
            mood_v = rctx["mood_v"]
            router = rctx["router"]
            mode = rctx["mode"]
            alloc = rctx["alloc"]

            def _budget(key, default_cap):
                if router is None or key not in alloc:
                    return default_cap
                return int(alloc[key])

            blocks = {}
            ws_cand_tids = []
            bel_used_ids = []
            bel_store = getattr(self.cognition, "beliefs", None)

            # 1. GlobalWorkspace
            ws = getattr(self.cognition, "workspace", None)
            ws_cap = _budget("workspace", 700)
            if ws is not None and ws_cap > 0:
                try:
                    ws_block = ws.render_prompt(iid, now=now)
                    if ws_block:
                        blocks["workspace"] = ws_block
                        header_len = len(ws_block.splitlines()[0]) if ws_block else 0
                        top_ws = ws.top(iid, limit=6, max_chars=max(0, min(700, ws_cap) - header_len - 1), now=now)
                        for it in top_ws:
                            key = str(it.get("key") or "")
                            if it.get("slot") == "thought" and key.startswith("bg:"):
                                try:
                                    ws_cand_tids.append(int(key[3:]))
                                except ValueError:
                                    pass
                except Exception:
                    log.exception("ошибка рендера GlobalWorkspace")

            # 2. BeliefStore
            bel_cap = _budget("beliefs", 450)
            if bel_cap > 0:
                try:
                    bel_rows = []
                    if self.recall and callable(getattr(self.recall, "beliefs", None)) and query:
                        bel_rows = self.recall.beliefs(iid, query, limit=6, q_vec=q_vec)
                    if bel_store is not None:
                        top_rows = bel_store.top_for(iid, limit=6)
                        seen_b = {b["id"] for b in bel_rows}
                        for b in top_rows:
                            if b["id"] not in seen_b and len(bel_rows) < 6:
                                seen_b.add(b["id"])
                                bel_rows.append(b)
                    if bel_rows:
                        bel_header = "Твои усвоенные уроки и наблюдения (учитывай на деле, не цитируй в лоб):"
                        bel_lines = []
                        max_b = max(80, min(450, bel_cap))
                        used_len = len(bel_header)
                        for b in bel_rows:
                            rule = str(b.get("rule") or "").strip()
                            if not rule:
                                continue
                            dom = str(b.get("domain") or "general").strip()
                            line = f"- [{dom}] {rule}"
                            if used_len + 1 + len(line) > max_b:
                                avail = max_b - used_len - 1 - len(f"- [{dom}] ")
                                if not bel_lines and avail >= 16:
                                    bel_lines.append(f"- [{dom}] {rule[:avail - 1].rstrip()}…")
                                    bel_used_ids.append(b["id"])
                                break
                            bel_lines.append(line)
                            used_len += 1 + len(line)
                            bel_used_ids.append(b["id"])
                        if bel_lines:
                            blocks["beliefs"] = (bel_header + "\n" + "\n".join(bel_lines))[:max_b]
                except Exception:
                    log.exception("ошибка подбора убеждений для промпта")

            # 3. LearningEngine
            learning_eng = getattr(self.cognition, "learning", None)
            learn_cap = _budget("learning", 360)
            if learning_eng is not None and query and learn_cap > 0 and is_agi_enabled(self.store, "agi.learning"):
                try:
                    learn_block = learning_eng.render_prompt(iid, query, now=now, max_chars=learn_cap)
                    if learn_block:
                        blocks["learning"] = learn_block
                except Exception:
                    log.exception("ошибка рендера LearningEngine для промпта")

            # 4. TheoryOfMind (только DM)
            tom_cap = _budget("tom", 260)
            if (
                not is_group
                and conv.get("user_id")
                and tom_eng is not None
                and tom_cap > 0
                and is_agi_enabled(self.store, "agi.tom")
            ):
                try:
                    tom_block = tom_eng.render_prompt(iid, conv["user_id"], now=now, max_chars=tom_cap)
                    if tom_block:
                        blocks["tom"] = tom_block
                except Exception:
                    log.exception("ошибка рендера TheoryOfMind для промпта")

            # 5. SocialGraph (только group)
            social_eng = getattr(self.cognition, "social", None)
            social_cap = _budget("social", 300)
            if is_group and social_eng is not None and social_cap > 0 and is_agi_enabled(self.store, "agi.social_graph"):
                try:
                    sp_ids = [m["user_id"] for m in history if m["role"] == "user" and m["user_id"]]
                    social_block = social_eng.render_group_prompt(iid, cid, speakers=sp_ids, max_chars=social_cap)
                    if social_block:
                        blocks["social"] = social_block
                except Exception:
                    log.exception("ошибка рендера SocialGraph для промпта")

            # 6. ReasoningEngine
            reas_eng = getattr(self.cognition, "reasoning", None)
            reas_cap = _budget("reasoning", 240)
            if reas_eng is not None and query and reas_cap > 0 and is_agi_enabled(self.store, "agi.reasoning"):
                try:
                    reas_block = reas_eng.render_prompt(iid, query, max_chars=reas_cap)
                    if reas_block:
                        blocks["reasoning"] = reas_block
                except Exception:
                    log.exception("ошибка рендера ReasoningEngine для промпта")

            # 7. AffectiveMemory (из _last_affect[cid], с безопасным read-only фоллбеком если хода ещё не было)
            affect_eng = getattr(self.cognition, "affect", None)
            affect_cap = _budget("affect", 220)
            if affect_eng is not None and affect_cap > 0 and is_agi_enabled(self.store, "agi.affect"):
                try:
                    aff_block = ""
                    if cid in self._last_affect:
                        if triggered_affect:
                            aff_block = affect_eng.render_prompt(triggered_markers=triggered_affect, max_chars=affect_cap)
                    elif route_text:
                        aff_block = affect_eng.render_prompt(iid, route_text, now=now, max_chars=affect_cap)
                    if aff_block:
                        blocks["affect"] = aff_block
                except Exception:
                    log.exception("ошибка рендера AffectiveMemory для промпта")

            # 8. NarrativeIdentity
            narr_eng = getattr(self.cognition, "narrative", None)
            narr_cap = _budget("narrative", 280)
            if narr_eng is not None and narr_cap > 0 and is_agi_enabled(self.store, "agi.narrative"):
                try:
                    narr_block = narr_eng.render_prompt(iid, now=now, max_chars=narr_cap)
                    if narr_block:
                        blocks["narrative"] = narr_block
                except Exception:
                    log.exception("ошибка рендера NarrativeIdentity для промпта")

            # 9. EpistemicVigilance
            ep_eng = getattr(self.cognition, "epistemic", None)
            ep_cap = _budget("epistemic", 260)
            if ep_eng is not None and ep_cap > 0 and is_agi_enabled(self.store, "agi.epistemic"):
                try:
                    ep_block = ep_eng.render_prompt(iid, query=route_text or query, max_chars=ep_cap)
                    if ep_block:
                        blocks["epistemic"] = ep_block
                except Exception:
                    log.exception("ошибка рендера EpistemicVigilance для промпта")

            # 10. CreativeStudio
            cr_eng = getattr(self.cognition, "creative", None)
            cr_cap = _budget("creative", 240)
            if cr_eng is not None and cr_cap > 0 and is_agi_enabled(self.store, "agi.creative"):
                try:
                    cr_block = cr_eng.render_prompt(iid, max_chars=cr_cap)
                    if cr_block:
                        blocks["creative"] = cr_block
                except Exception:
                    log.exception("ошибка рендера CreativeStudio для промпта")

            # 11. CounterfactualSimulator (только при should_simulate==True -> быстрый детерминированный simulate_options!)
            cf_eng = getattr(self.cognition, "counterfactual", None)
            cf_cap = _budget("counterfactual", 240)
            if cf_eng is not None and cf_cap > 0 and is_agi_enabled(self.store, "agi.counterfactual"):
                try:
                    cf_dom = "mc" if active_game == "minecraft" else "dialogue"
                    if cf_eng.should_simulate(iid, route_text, tom=tom_model, mood_v=mood_v, domain=cf_dom):
                        cf_res = cf_eng.simulate_options(iid, route_text, domain=cf_dom, tom=tom_model)
                        cf_block = cf_eng.render_prompt(cf_res, max_chars=cf_cap)
                        if cf_block:
                            blocks["counterfactual"] = cf_block
                except Exception:
                    log.exception("ошибка рендера CounterfactualSimulator для промпта")

            # 12. SkillLibrary
            skills_eng = getattr(self.cognition, "skills", None)
            sk_cap = _budget("skills", 220)
            if skills_eng is not None and query and sk_cap > 0 and is_agi_enabled(self.store, "agi.skills"):
                try:
                    sk_block = skills_eng.render_for_planner(iid, query, domain=None, limit=2)
                    if sk_block:
                        blocks["skills"] = sk_block
                except Exception:
                    log.exception("ошибка рендера SkillLibrary для промпта")

            # 13. ProspectiveMemory (приближающиеся годовщины и активные ритмы)
            prosp_eng = getattr(self.cognition, "prospective", None)
            if prosp_eng is not None and is_agi_enabled(self.store, "agi.prospective"):
                try:
                    prosp_block = prosp_eng.render_prompt(iid, now=now, max_chars=260)
                    if prosp_block:
                        blocks["prospective"] = prosp_block
                except Exception:
                    log.exception("ошибка рендера ProspectiveMemory для промпта")

            # 14. StyleCalibrator (активная калибровка стиля)
            cal_eng = getattr(self.cognition, "calibration", None)
            if cal_eng is not None and is_agi_enabled(self.store, "agi.calibration"):
                try:
                    cal_block = cal_eng.render_prompt(iid, max_chars=200)
                    if cal_block:
                        blocks["calibration"] = cal_block
                except Exception:
                    log.exception("ошибка рендера StyleCalibrator для промпта")

            # 15. ToolRegistry (компактный список доступных инструментов)
            tools_eng = getattr(self.cognition, "tools", None)
            if tools_eng is not None and is_agi_enabled(self.store, "agi.tools"):
                try:
                    tools_block = tools_eng.describe_for_prompt(iid, max_chars=200)
                    if tools_block:
                        blocks["tools"] = tools_block
                except Exception:
                    log.exception("ошибка рендера ToolRegistry для промпта")

            # Сборка блоков через DynamicContextRouter (#11)
            if router is not None and callable(getattr(router, "assemble", None)):
                try:
                    combined_cog, route_meta = router.assemble(mode, blocks)
                except Exception:
                    log.exception("ошибка DynamicContextRouter.assemble")
                    combined_cog = "\n\n".join(v for v in blocks.values() if v)
                    route_meta = {"mode": mode, "chars": len(combined_cog), "total_cap": 0, "included": list(blocks.keys())}
            else:
                combined_cog = "\n\n".join(v for v in blocks.values() if v)
                route_meta = {"mode": "fallback", "chars": len(combined_cog), "total_cap": 0, "included": list(blocks.keys())}

            if s2_block:
                route_meta["system2"] = True
            self.last_route[cid] = route_meta
            if combined_cog:
                parts.append(combined_cog)
            if s2_block:
                parts.append(s2_block)

            included_set = set(route_meta.get("included") or ())
            if "workspace" in included_set and ws_cand_tids:
                try:
                    marks = ",".join("?" * len(ws_cand_tids))
                    unshared = self.store.all(
                        f"SELECT id FROM thoughts WHERE instance_id=? AND kind='bg' AND shared=0 AND id IN ({marks})",
                        iid, *ws_cand_tids,
                    )
                    self.shown_thoughts[cid] = [r["id"] for r in unshared]
                except Exception:
                    log.exception("не удалось отметить кандидатов показанных мыслей")
            if "beliefs" in included_set and bel_used_ids and bel_store is not None and callable(getattr(bel_store, "touch_used", None)):
                try:
                    bel_store.touch_used(iid, bel_used_ids, now=now)
                except Exception:
                    log.exception("не удалось обновить touch_used для убеждений")
        if self.desktop and self.desktop.is_enabled():
            try:
                desk_block = self.desktop.prompt_block(iid, now=self.now())
                if desk_block:
                    parts.append(desk_block)
            except Exception:
                log.exception("ошибка рендера DesktopVision для промпта")
        chat = self.target_chat(cid)
        if chat:
            parts.append(prompts.PLATFORM.get(chat["platform"], ""))
        dc_plat = self.platforms.get("discord")
        if dc_plat and hasattr(dc_plat, "get_voice_context"):
            vc_ctx = dc_plat.get_voice_context(chat["ext_id"] if chat and chat["platform"] == "discord" else None)
            if vc_ctx:
                parts.append("Голосовой канал Discord (недавние реплики):\n" + vc_ctx)
        block = self.timing(conv, history)
        if block:
            parts.append(block)
        emoji = self.char.react_emoji_at(bond)
        plat = self.platforms.get(chat["platform"]) if chat else None
        if plat:
            emoji = [e for e in emoji if plat.can_react(e)]
        if emoji and conv["kind"] == "dm":
            parts.append(prompts.REACTIONS.format(emoji=" ".join(emoji)))
        avoid = self.repeats.avoid(self.mine(cid))
        if avoid:
            parts.append(prompts.REPEAT_AVOID.format(items="; ".join(avoid)))
        if situation:
            parts.append("СЕЙЧАС: " + situation)
        rules = [r for r in self.char.get("rules", []) or [] if isinstance(r, str)]
        if rules:
            parts.append("Особые указания (важнее всего остального):\n" + "\n".join(f"- {r}" for r in rules))
        if stage and stage.get("prompt"):  # длинный промпт — модель забывает этап; напоминание рядом с ответом
            first = re.split(r"(?<=[.!?])\s", stage["prompt"].strip(), maxsplit=2)
            parts.append(prompts.STAGE_REMINDER.format(name=stage.get("name", ""), line=" ".join(first[:2])[:300]))
        parts.append(hint)
        parts.append(prompts.JSON_REMINDER)
        return "\n\n".join(p for p in parts if p)

    # ---------- куда писать ----------
    def target_chat(self, cid):
        """Чат, куда отвечать: где он писал последним (личка общая для всех платформ)."""
        last = self.store.one("SELECT platform, chat_ext FROM messages WHERE conv_id=? AND role='user' AND platform!='' "
                              "ORDER BY id DESC LIMIT 1", cid)
        chats = self.ident.chats_of(cid)
        live = [c for c in chats if c["platform"] in self.platforms and self.platforms[c["platform"]].can_deliver(c["ext_id"])]
        if last:
            for c in live:
                if c["platform"] == last["platform"] and c["ext_id"] == last["chat_ext"]:
                    return dict(c, server=self.conv_state(cid).get("server", ""))
        return dict(live[0], server="") if live else None

    # ---------- действия ----------
    def fake_links(self, cid, rep):
        """Ссылки на Lichess в её сообщениях, которых не существует (выдуманные моделью)."""
        from .chess import LINK_RE
        return [u for t, _ in rep.messages for u in LINK_RE.findall(t)
                if self.chess is None or not self.chess.link_ok(u, cid)]

    def scrub_links(self, cid, rep):
        """Выдуманные ссылки на Lichess вырезаются из её сообщений. True — были такие.
        Настоящую ссылку на вызов отправляет только код (действие chess), отдельным сообщением."""
        from .chess import LINK_RE  # без python-chess модуль тоже импортируется
        fake = False
        out = []
        for text, ref in rep.messages:
            for url in LINK_RE.findall(text):
                if self.chess is not None and self.chess.link_ok(url, cid):
                    continue
                fake = True
                log.warning("выдуманная ссылка вырезана: %s", url)
                text = text.replace(url, "")
            text = re.sub(r"[ \t]{2,}", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()
            if text:
                out.append((text, ref))
        rep.messages = out
        if fake and not out and rep.decision == "reply":
            rep.decision = "react" if rep.reaction else "silent"
        return fake

    async def act(self, cid, rep, default_reply=None, react_to=None):
        conv = self.ident.conv(cid)
        iid = conv["instance_id"]
        day = f"{self.clock.now():%d.%m}"
        search_q = None
        calc_code = None
        screen_q = None
        if self.scrub_links(cid, rep) and self.chess and self.chess.ready \
                and not any(str(a.get("type", "")).lower() == "chess" for a in rep.actions):
            # дала «ссылку на партию» словами — значит, собралась бросить вызов: бросаем по-настоящему
            log.info("обещала вызов ссылкой, но без действия — бросаю вызов сама")
            rep.actions = list(rep.actions) + [{"type": "chess"}]
        for a in rep.actions:
            kind = str(a.get("type", "")).lower()
            text = str(a.get("text") or "").strip()[:400]
            if kind == "remember" and text:
                self.store.run("INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                               iid, cid, "note", day, text, self.now())
                log.info("заметка: %s", text)
            elif kind == "name" and text and conv["kind"] == "dm":
                nick = text.strip("«»\"' ")[:40]
                self.relation(iid, conv["user_id"])
                self.store.run("UPDATE relations SET nickname=? WHERE instance_id=? AND user_id=?",
                               nick, iid, conv["user_id"])
                log.info("он дал ей имя: %s", nick)
            elif kind == "event" and text:
                sig = int(a.get("significance") or 1)
                self.store.run("INSERT INTO events(instance_id, ts, kind, text, significance, source, told) "
                               "VALUES(?,?,?,?,?,?,1)", iid, self.now(), "mention", text, max(1, min(sig, 5)), "chat")
                log.info("в журнал: %s", text)
            elif kind == "promise" and text:
                minutes = min(max(float(a.get("minutes") or 5), 0.5), MAX_PROMISE_MIN)
                self.store.run("INSERT INTO tasks(instance_id, conv_id, due, kind, text, created) VALUES(?,?,?,?,?,?)",
                               iid, cid, self.now() + minutes * 60, "promise", text, self.now())
                log.info("обещание через %.0f мин: %s", minutes, text)
            elif kind == "story" and conv["kind"] == "dm" and self.initiative:
                bid = str(a.get("id") or text).strip()
                beat = self.initiative.ripe_beat(iid, conv, self.now())
                if beat and beat["id"] == bid:
                    self.initiative.tell_beat(iid, conv, bid, self.now())
            elif kind == "chess" and self.chess and self.chess.ready:
                self.spawn(self.chess.challenge(cid, str(a.get("tc") or text)))
                self.patch_conv(cid, chess_offer=self.now())
            elif kind == "lichess" and self.chess and self.chess.ready:
                nick = str(a.get("nick") or text).strip()
                if nick:
                    self.spawn(self.chess.link(cid, nick))
            elif kind == "search":
                search_q = str(a.get("query") or text).strip()[:120] or None
            elif kind == "screen":
                screen_q = str(a.get("question") or a.get("query") or text).strip()[:240]
            elif kind == "mc" and "minecraft" in self.platforms:
                self.spawn(self.platforms["minecraft"].exec_action(a))
            elif kind == "mc_goal" and self.cognition and getattr(self.cognition, "mc_planner", None):
                goal_text = str(a.get("goal") or a.get("title") or text).strip()[:240]
                mc_plat = self.platforms.get("minecraft")
                if (
                    goal_text
                    and mc_plat is not None
                    and getattr(mc_plat, "in_world", False)
                    and (not callable(getattr(mc_plat, "can_deliver", None)) or mc_plat.can_deliver())
                    and not getattr(mc_plat, "_handling_event", False)
                ):
                    self.spawn(self.cognition.mc_planner.run_goal(cid, iid, goal_text))
                    log.info("mc_goal запущен: %s", goal_text)
            elif kind == "goal" and self.cognition and getattr(self.cognition, "goals", None):
                op = str(a.get("op") or "add").strip().lower()
                gm = self.cognition.goals
                title = str(a.get("title") or text).strip()
                try:
                    if op == "add" and title:
                        gid = gm.add(
                            iid,
                            title=title,
                            domain=str(a.get("domain") or "life"),
                            why=str(a.get("why") or ""),
                            priority=a.get("priority", 2),
                            bias_act=str(a.get("bias_act") or ""),
                            bias_project=str(a.get("bias_project") or ""),
                            steps=a.get("steps") if isinstance(a.get("steps"), list) else None,
                            now=self.now(),
                        )
                        log.info("цель #%s добавлена: %s", gid, title)
                    elif op in ("done", "pause", "paused", "abandoned", "active"):
                        gid = None
                        raw_id = a.get("id") if a.get("id") is not None else a.get("goal_id")
                        if raw_id is not None:
                            try:
                                gid = int(str(raw_id).strip().lstrip("#"))
                            except (TypeError, ValueError):
                                gid = None
                        if gid is None and title:
                            low_t = title.lower()
                            for g in gm.list_all(iid, limit=30):
                                if g["title"].lower() == low_t or low_t in g["title"].lower():
                                    gid = g["id"]
                                    break
                        if gid is not None:
                            status = "paused" if op == "pause" else op
                            gm.set_status(iid, gid, status, progress=a.get("progress"), now=self.now())
                            log.info("цель #%s → %s", gid, status)
                except Exception:
                    log.exception("действие goal не выполнилось")
            elif (
                kind == "learn"
                and self.cognition
                and getattr(self.cognition, "learning", None)
                and is_agi_enabled(self.store, "agi.learning")
            ):
                topic = str(a.get("topic") or a.get("name") or text).strip()
                summary = str(a.get("summary") or "").strip()
                correction = str(a.get("correction") or "").strip()
                misconception = str(a.get("misconception") or "").strip()
                domain = str(a.get("domain") or "general").strip() or "general"
                gaps = a.get("gaps") if a.get("gaps") is not None else a.get("gap")
                if topic:
                    try:
                        now_l = self.now()
                        bus = getattr(self.cognition, "event_bus", None)
                        if correction:
                            if gaps or domain.lower() != "general":
                                self.cognition.learning.learn_concept(
                                    iid, topic, summary="", domain=domain, gaps=gaps, source="chat", now=now_l,
                                )
                            cid_c = self.cognition.learning.record_correction(
                                iid, topic, misconception=misconception, correction=correction, now=now_l,
                            )
                            log.info("поправка знания #%s: %s", cid_c, topic)
                            if bus is not None and cid_c:
                                bus.emit(
                                    iid,
                                    "concept_corrected",
                                    {
                                        "concept_id": cid_c,
                                        "topic": topic,
                                        "domain": domain,
                                        "misconception": misconception,
                                        "correction": correction,
                                    },
                                    source="mind.act",
                                    now=now_l,
                                )
                        else:
                            cid_c = self.cognition.learning.learn_concept(
                                iid, topic, summary=summary, domain=domain, gaps=gaps, source="chat", now=now_l,
                            )
                            log.info("усвоено понятие #%s: %s", cid_c, topic)
                            if bus is not None and cid_c:
                                bus.emit(
                                    iid,
                                    "concept_learned",
                                    {
                                        "concept_id": cid_c,
                                        "topic": topic,
                                        "domain": domain,
                                        "summary": summary[:200],
                                    },
                                    source="mind.act",
                                    now=now_l,
                                )
                    except Exception:
                        log.exception("действие learn не выполнилось")
            elif (
                kind == "hypothesis"
                and self.cognition
                and getattr(self.cognition, "reasoning", None)
                and is_agi_enabled(self.store, "agi.reasoning")
            ):
                statement = str(a.get("statement") or text).strip()
                prediction = str(a.get("prediction") or "").strip()
                domain = str(a.get("domain") or "general").strip() or "general"
                conf = a.get("confidence", 0.5)
                if statement:
                    try:
                        hid = self.cognition.reasoning.propose(
                            iid, domain, statement, prediction=prediction, confidence=conf, now=self.now(),
                        )
                        log.info("гипотеза #%s: %s", hid, statement[:80])
                    except Exception:
                        log.exception("действие hypothesis не выполнилось")
            elif (
                kind == "calc"
                and self.cognition
                and getattr(self.cognition, "sandbox", None)
                and is_agi_enabled(self.store, "agi.sandbox")
            ):
                code = str(a.get("code") or text).strip()[:2000]
                if code:
                    calc_code = code
            elif (
                kind == "fact_check"
                and self.cognition
                and getattr(self.cognition, "epistemic", None)
                and is_agi_enabled(self.store, "agi.epistemic")
            ):
                claim = str(a.get("claim") or text).strip()[:360]
                if claim:
                    self.spawn(self._run_fact_check(iid, claim, now=self.now()))
                    log.info("запущен фактчекинг: %s", claim[:80])
            elif (
                kind == "creative"
                and self.cognition
                and getattr(self.cognition, "creative", None)
                and is_agi_enabled(self.store, "agi.creative")
            ):
                op = str(a.get("op") or "start").strip().lower()
                title = str(a.get("title") or text).strip()[:160]
                proj_kind = str(a.get("kind") or "note").strip().lower()
                inspiration = str(a.get("inspiration") or "").strip()[:300]
                steps_arg = a.get("steps") if isinstance(a.get("steps"), list) else None
                raw_pid = a.get("id") if a.get("id") is not None else a.get("project_id")
                pid = None
                if raw_pid is not None and not isinstance(raw_pid, bool):
                    try:
                        pid = int(str(raw_pid).strip().lstrip("#"))
                    except (TypeError, ValueError):
                        pid = None
                cr = self.cognition.creative
                try:
                    if op in ("start", "create", "add") and title:
                        new_pid = cr.create(
                            iid, title, kind=proj_kind, inspiration=inspiration,
                            steps=steps_arg, now=self.now(),
                        )
                        log.info("творческий проект #%s создан: %s", new_pid, title[:80])
                    elif op in ("step", "advance"):
                        if pid is None and title:
                            low_t = title.lower()
                            for p in cr.list_all(iid, limit=20):
                                if p["title"].lower() == low_t or low_t in p["title"].lower():
                                    pid = p["id"]
                                    break
                            if pid is None:
                                pid = cr.create(
                                    iid, title, kind=proj_kind, inspiration=inspiration,
                                    steps=steps_arg, now=self.now(),
                                )
                        self.spawn(self._run_creative_action(iid, pid, now=self.now()))
                        log.info("запущен шаг творческого проекта (id=%s)", pid)
                except Exception:
                    log.exception("действие creative не выполнилось")
            elif (
                kind == "research"
                and self.cognition
                and getattr(self.cognition, "research", None)
                and is_agi_enabled(self.store, "agi.deep_research")
                and not self.asleep(iid)
            ):
                topic = str(a.get("topic") or a.get("query") or text).strip()[:200]
                if topic:
                    self.spawn(self._run_research_action(iid, topic, now=self.now()))
                    log.info("запущено глубокое исследование: %s", topic[:80])
            elif (
                kind == "ingest"
                and self.cognition
                and getattr(self.cognition, "ingestion", None)
                and is_agi_enabled(self.store, "agi.ingestion")
            ):
                url = str(a.get("url") or text).strip()[:1000]
                if url:
                    self.spawn(self._run_ingest_url_action(iid, url, now=self.now()))
                    log.info("запущено усвоение URL: %s", url[:100])
            elif (
                kind == "tool"
                and self.cognition
                and getattr(self.cognition, "tools", None)
                and is_agi_enabled(self.store, "agi.tools")
            ):
                t_name = str(a.get("name") or a.get("tool") or "").strip().lower()
                t_args = a.get("args") if isinstance(a.get("args"), dict) else {}
                if t_name:
                    self.spawn(self._run_tool_action(iid, t_name, t_args, now=self.now()))
                    log.info("запущен инструмент: %s", t_name)
            elif kind == "tricky" and self.tricky and self.tricky.online:
                self.spawn(self.tricky.exec_action(a))
        if rep.reaction and rep.decision in ("reply", "react") and react_to:
            self.spawn(self.send_reaction(cid, conv, react_to, rep.reaction))
        if rep.decision == "later":
            minutes = min(max(float(rep.later.get("minutes") or 10), 1), MAX_LATER_MIN)
            why = str(rep.later.get("why") or "")[:200]
            self.patch_conv(cid, later_until=self.now() + minutes * 60, later_why=why)  # сообщения ждут
            self.store.run("INSERT INTO tasks(instance_id, conv_id, due, kind, text, created) VALUES(?,?,?,?,?,?)",
                           iid, cid, self.now() + minutes * 60, "later", why, self.now())
            log.info("ответит позже, через %.0f мин: %s", minutes, why)
            return "later"
        result = "none"
        if rep.decision == "reply" and rep.messages:
            result = "sent" if await self.deliver(cid, rep, default_reply) else "failed"
        else:
            log.info("решила %s", "поставить только реакцию" if rep.decision == "react" else "промолчать")
        if calc_code and self.cognition and getattr(self.cognition, "sandbox", None) and is_agi_enabled(self.store, "agi.sandbox"):
            calc_res = await self.do_calc(cid, calc_code)
            if result != "sent" and calc_res == "sent":
                result = "sent"
        if screen_q is not None:
            if self.desktop and self.desktop.is_enabled():
                scr_res = await self.do_screen(cid, screen_q)
                if result != "sent" and scr_res == "sent":
                    result = "sent"
            else:
                log.info("экран: действие screen пропущено (зрение рабочего стола выключено)")
        if search_q and self.search and self.now() - self.last_search_ts > SEARCH_COOLDOWN:
            await self.do_search(cid, search_q)
        return result

    async def send_reaction(self, cid, conv, msg_ext, emoji):
        emoji = emoji.replace("️", "").strip()
        chat = self.target_chat(cid)
        if not chat:
            return
        plat = self.platforms.get(chat["platform"])
        allowed = self.char.react_emoji_at(self.bond(conv))
        if not plat or emoji not in allowed or not plat.can_react(emoji):
            log.info("реакция %r не подходит, пропускаю", emoji)
            return
        if self.conv_state(cid).get("reacted_id") == msg_ext:
            return
        await self.pause(0.5, 2)
        if await plat.react(chat["ext_id"], msg_ext, emoji):
            self.patch_conv(cid, reacted_id=msg_ext)
            log.info("реакция %s", emoji)

    async def do_search(self, cid, query):
        self.last_search_ts = self.now()
        log.info("ищет: %s", query)
        t0 = self.now()
        results = await self.search.find(query)
        wait = random.uniform(10, 30) - (self.now() - t0)  # «ушла гуглить и читать»
        if wait > 0:
            await self.pause(wait, wait)
        situation = (prompts.SEARCH_DONE.format(query=query, results=results) if results
                     else prompts.SEARCH_EMPTY.format(query=query))
        rep = await self.think(cid, self.recent(cid), situation, is_followup=True)
        if rep:
            rep.actions = [a for a in rep.actions if a.get("type") != "search"]
            await self.act(cid, rep)

    async def do_calc(self, cid, code):
        conv = self.ident.conv(cid)
        iid = conv["instance_id"]
        res = self.cognition.sandbox.run(code)
        log.info("песочница: %s → ok=%s (%s)", code[:120], res.get("ok"), (res.get("result") or res.get("error") or "")[:120])
        if res.get("ok"):
            result_str = res.get("result") or res.get("output") or "(пусто)"
            if res.get("output") and res.get("result") and res["output"] != res["result"]:
                result_str = f"{res['result']} (вывод: {res['output'][:200]})"
            ep = getattr(self.cognition, "epistemic", None)
            if ep is not None and is_agi_enabled(self.store, "agi.epistemic"):
                try:
                    ep.record_claim(
                        iid,
                        f"Расчёт `{code[:140]}` = {result_str[:160]}",
                        source_kind="sandbox_calc",
                        reliability=0.95,
                        evidence=f"SafeSandbox ({res.get('steps', 0)} шагов)",
                        now=self.now(),
                    )
                except Exception:
                    log.exception("эпистемика: ошибка записи результата расчёта")
        else:
            result_str = f"ошибка расчёта: {res.get('error') or 'не удалось выполнить'}"
        situation = prompts.SANDBOX_DONE.format(code=code[:240], result=result_str[:400])
        rep = await self.think(cid, self.recent(cid), situation, is_followup=True)
        if rep:
            rep.actions = [a for a in rep.actions if str(a.get("type", "")).lower() != "calc"]
            return await self.act(cid, rep)
        return "none"

    async def do_screen(self, cid, question=""):
        if not self.desktop or not self.desktop.is_enabled():
            log.info("экран: пропущено (зрение рабочего стола выключено)")
            return "none"
        conv = self.ident.conv(cid)
        iid = conv["instance_id"]
        try:
            res = await self.desktop.inspect(iid, question=question, now=self.now())
        except Exception:
            log.exception("экран: ошибка inspect")
            return "none"
        if not res or not res.get("ok"):
            reason = (res or {}).get("reason") or "недоступно"
            if (res or {}).get("blocked"):
                log.info("экран: пропущено по приватности (%s)", reason)
            else:
                log.info("экран: не удалось посмотреть (%s)", reason)
            return "none"
        win = res.get("window") if isinstance(res.get("window"), dict) else {}
        w_title = " ".join(str(win.get("title") or "").split()).strip()
        w_proc = str(win.get("process") or "").strip()
        if w_title and w_proc:
            window_lbl = f"{w_title} ({w_proc})"[:80]
        else:
            window_lbl = (w_title or w_proc or "рабочий стол")[:80]
        text = str(res.get("text") or "").strip()[:500]
        situation = prompts.SCREEN_DONE.format(window=window_lbl, text=text)
        rep = await self.think(cid, self.recent(cid), situation, is_followup=True)
        if rep:
            rep.actions = [a for a in rep.actions if str(a.get("type", "")).lower() != "screen"]
            return await self.act(cid, rep)
        return "none"

    async def _run_fact_check(self, iid, claim, now=None):
        try:
            ep = getattr(self.cognition, "epistemic", None) if self.cognition else None
            if ep is None:
                return None
            res = await ep.fact_check(iid, claim, search=self.search, llm=self.llm, now=now)
            log.info("фактчекинг #%s: «%s» → %s (%.2f)", iid, claim[:60],
                     (res or {}).get("status"), float((res or {}).get("reliability") or 0.0))
            bus = getattr(self.cognition, "event_bus", None) if self.cognition else None
            if res and bus is not None:
                try:
                    bus.emit(
                        iid,
                        "fact_checked",
                        {
                            "claim_id": res.get("id"),
                            "claim": str(res.get("claim") or "")[:200],
                            "status": res.get("status"),
                            "reliability": res.get("reliability"),
                            "evidence": str(res.get("evidence") or "")[:200],
                        },
                        source="epistemic",
                        now=now,
                    )
                except Exception:
                    log.debug("fact_checked emit failed", exc_info=True)
            return res
        except Exception:
            log.exception("фактчекинг не удался")
            return None

    async def _run_creative_action(self, iid, pid, now=None):
        try:
            cr = getattr(self.cognition, "creative", None) if self.cognition else None
            if cr is None:
                return None
            res = await cr.advance_project(iid, self, now=now, project_id=pid, force=True)
            if res and res.get("finished"):
                bus = getattr(self.cognition, "event_bus", None)
                if bus is not None:
                    try:
                        bus.emit(
                            iid,
                            "creative_done",
                            {
                                "project_id": res.get("id"),
                                "title": res.get("title") or "",
                                "kind": res.get("kind") or "note",
                                "inspiration": res.get("inspiration") or "",
                            },
                            source="creative",
                            now=now if now is not None else self.now(),
                        )
                    except Exception:
                        log.debug("не удалось отправить событие creative_done", exc_info=True)
            return res
        except Exception:
            log.exception("творческий шаг из диалога не удался")
            return None

    async def _run_research_action(self, iid, topic, now=None):
        try:
            dr = getattr(self.cognition, "research", None) if self.cognition else None
            if dr is None or self.asleep(iid):
                return None
            res = await dr.investigate(iid, self, topic, now=now)
            if res:
                log.info("исследование #%s завершено: «%s» (шагов %d, понятий %d)",
                         res.get("id"), topic[:60], int(res.get("hops") or 0), len(res.get("concepts_created") or []))
            return res
        except Exception:
            log.exception("исследование из диалога не удалось")
            return None

    async def _run_ingest_url_action(self, iid, url, now=None):
        try:
            ing = getattr(self.cognition, "ingestion", None) if self.cognition else None
            if ing is None:
                return None
            res = await ing.ingest_url(iid, url, mind=self, now=now)
            log.info("усвоение URL #%s: ok=%s (%s)", iid, res.get("ok"), (res.get("title") or res.get("error") or "")[:80])
            return res
        except Exception:
            log.exception("усвоение URL из диалога не удалось")
            return None

    async def _run_ingest_bytes(self, iid, data, filename, now=None):
        try:
            ing = getattr(self.cognition, "ingestion", None) if self.cognition else None
            if ing is None:
                return None
            res = await ing.ingest_bytes(iid, data, filename, mind=self, now=now)
            log.info("авто-усвоение файла «%s»: ok=%s (понятий %d)",
                     filename[:60], res.get("ok"), len(res.get("concepts_extracted") or []))
            return res
        except Exception:
            log.exception("авто-усвоение файла «%s» не удалось", filename[:60])
            return None

    async def _run_tool_action(self, iid, tool_name, args, now=None):
        try:
            tools = getattr(self.cognition, "tools", None) if self.cognition else None
            if tools is None:
                return None
            t = now if now is not None else self.now()
            res = await tools.execute(iid, tool_name, args, mind=self, now=t)
            ws = getattr(self.cognition, "workspace", None)
            if res.get("ok") and ws is not None:
                payload = res.get("result")
                if isinstance(payload, dict):
                    val_s = str(
                        payload.get("result")
                        or payload.get("summary")
                        or payload.get("title")
                        or payload.get("feed_title")
                        or payload
                    )
                else:
                    val_s = str(payload or "")
                note = f"инструмент {tool_name}: {' '.join(val_s.split())[:140]}"
                try:
                    ws.put(iid, "curiosity", f"tool:{tool_name}", note[:190], salience=0.60, ttl_sec=6 * 3600, now=t)
                except Exception:
                    log.debug("не удалось записать итог инструмента в GlobalWorkspace", exc_info=True)
            log.info("инструмент %s: ok=%s%s", tool_name, res.get("ok"),
                     f" ({res.get('error')})" if res.get("error") else "")
            return res
        except Exception:
            log.exception("инструмент %s из диалога упал", tool_name)
            return None

    # ---------- доставка ----------
    def limit_rare(self, cid, part):
        """Словечки из карточки (rare: {"=)": 10}) — не чаще раза в N её сообщений."""
        for token, n in self.char.rare.items():
            if token not in part:
                continue
            mine = [m["content"] for m in self.recent(cid, int(n) * 3) if m["role"] == "assistant"][-int(n):]
            if any(token in t for t in mine):
                part = re.sub(r"\s*" + re.escape(token), "", part).strip()
        return part

    async def deliver(self, cid, rep, default_reply=None):
        chat = self.target_chat(cid)
        if not chat:
            log.warning("разговор %s: некуда отправить (платформа не подключена)", cid)
            return False
        plat = self.platforms[chat["platform"]]
        conv = self.ident.conv(cid)
        bond = self.bond(conv)
        style = dict(self.char.typing_at(bond))
        if self.sim:  # перегрелась от эмоций — глючит (это и есть Пур 01)
            g = (self.char.get("sim") or {}).get("mood", {}).get("glitch") or {}
            a = self.sim.get(conv["instance_id"])["mood"]["a"]
            lo = float(g.get("from_arousal", 0.7))
            if a > lo:
                style["glitch"] = max(float(style.get("glitch", 0) or 0), float(g.get("max_chance", 0.25)) * (a - lo) / (1 - lo))
        parts = [(TAG_RE.sub("", t).strip(), r) for t, r in rep.messages]
        parts = [(re.sub(rf"^\s*{re.escape(self.char.name)}\s*:\s*", "", t), r) for t, r in parts if t]
        multi_reply = sum(1 for _, r in parts if r) > 1
        max_parts = max(rep.max_parts, 3) if multi_reply else rep.max_parts
        if len(parts) > max_parts:  # лишнее склеиваем в последнее
            parts = parts[:max_parts - 1] + [("\n".join(t for t, _ in parts[max_parts - 1:]), parts[max_parts - 1][1])]
        sent = False
        for i, (text, ref) in enumerate(parts):
            reply_to = rep.refs.get(ref.lstrip("↩[").rstrip("]")) if ref else None
            reply_to = reply_to or (default_reply if i == 0 else None)
            if sent:
                await (self.pause(4, 12) if random.random() < 0.15 else self.pause(0.4, 2))
            elif random.random() < 0.1:
                await self.pause(2, 6)
            text = self.limit_rare(cid, text)
            if not text:
                continue
            text = humanize(text, style)
            shown, fix = (text, None) if cid in self.careful else add_typo(text, style)
            if cid not in self.careful:
                shown = add_glitch(shown, style)
            await self.type_for(plat, chat["ext_id"], shown)
            try:
                ext = await plat.send(chat["ext_id"], shown, reply_to=reply_to)
            except Exception:
                log.exception("не удалось отправить")
                return sent
            self.add_message(cid, "assistant", text, chat["platform"], chat["ext_id"], ext)  # в памяти — без опечатки
            log.info("ответила в %s: %s", chat["platform"], text[:200])
            if not sent and self.tricky and self.tricky.online and chat["platform"] != "minecraft":
                self.spawn(self.tricky.toast(shown))
            if not sent and chat["platform"] == "discord" and hasattr(plat, "has_voice") and plat.has_voice(chat["ext_id"]):
                self.spawn(plat.voice_say(chat["ext_id"], " ".join(t for t, _ in parts)))
            sent = True
            if fix:
                await self.pause(1, 4)
                await plat.typing(chat["ext_id"])
                await self.pause(0.8, 1.5)
                try:
                    await plat.send(chat["ext_id"], "*" + fix)
                except Exception:
                    pass
        return sent

    async def type_for(self, plat, chat_ext, text):
        if self.fast:
            return
        if getattr(plat, "fast_typing", False):
            await self.clock.sleep(min(max(len(text) / random.uniform(14, 22), 0.4), 2.5))
            return
        secs = min(max(len(text) / random.uniform(5, 10), 1.2), 15)
        r = random.random()
        if len(text) > 25 and r < 0.2:  # начала, задумалась, продолжила
            first = random.uniform(2, min(5, secs))
            await self._typing_for(plat, chat_ext, first)
            secs = max(secs - first, 1.2)
            await self.clock.sleep(random.uniform(6, 15))
        elif r < 0.25:  # долго печатала, стёрла, написала заново
            await self._typing_for(plat, chat_ext, random.uniform(3, 9))
            await self.clock.sleep(random.uniform(8, 20))
        await self._typing_for(plat, chat_ext, secs)

    async def _typing_for(self, plat, chat_ext, secs):
        end = self.now() + secs
        while True:
            await plat.typing(chat_ext)
            left = end - self.now()
            if left <= 0:
                break
            await self.clock.sleep(min(4, left))
