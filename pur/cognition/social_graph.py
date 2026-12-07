"""SocialGraph: групповой социальный граф и профиль канала (zero-LLM).

Отслеживает в таблицах `social_edges` и `group_profiles` без LLM-вызовов:
- канонические рёбра между участниками (`user_a < user_b`): количество взаимодействий,
  аффинити `[0.05, 0.99]` и тип отношений (`acquaintance`, `banter`, `friend`, `tense`)
  по ответам (`reply_to_user_id`), совместному участию (`recent_speakers`) и русским
  тональным маркерам;
- профиль группы: повторяющиеся канальные термины/мемы (`memes`), знатоков тем (`experts`)
  по техническим и хобби-доменам, и общую атмосферу чата (`vibe`);
- компактный промпт для групповых чатов (`render_group_prompt` / `render_prompt`)
  и полную сводку (`snapshot`) для Пульта.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

from ..recall import STOP as RECALL_STOP

log = logging.getLogger("cognition.social_graph")

MAX_MEMES = 12
MAX_EXPERTS = 8
MAX_RECENT_WINDOW = 4
EXPERT_THRESHOLD = 3
MEME_MIN_COUNT = 3

_TOKEN_RE = re.compile(r"[a-zа-яё0-9][a-zа-яё0-9_-]{2,}", re.I)
_QUOTED_RE = re.compile(r"[«\"]([^«»\"\n]{3,36})[»\"]")
_HASHTAG_RE = re.compile(r"#([a-zа-яё0-9_]{3,28})", re.I)

_BANTER_RE = re.compile(
    r"(?:а?хах\w*|лол\b|кек\b|ржу\w*|подкол\w*|тролл\w*|шутк\w*|прикол\w*|"
    r"смешн\w*|хех\w*|ага\s+щас|ну\s+ты\s+да[её]шь|\){3,}|[😂🤣😏😜😉😈])",
    re.I,
)
_WARM_RE = re.compile(
    r"(?:спасиб\w*|спс\b|класс\w*|круто|соглас(?:ен|на)|молодец|красав\w*|"
    r"выручил\w*|помог\w*|отличн\w*|супер\b|поддержива\w*|плюсу\w*|\+1\b|"
    r"бро\b|дружище|уважаю|огонь\b|[❤️🔥👍🙌✨])",
    re.I,
)
_TENSE_RE = re.compile(
    r"(?:бред\b|чушь\b|глупост\w*|ерунд\w*|не\s+неси|заткни\w*|достал\w*|"
    r"бесит\w*|идиот\w*|туп(?:ой|ая|ое|ые)|хватит\s+спор\w*|ты\s+не\s+прав\w*|"
    r"полная\s+фигн\w*|отстань|надоел\w*|раздража\w*|сам\s+дурак|не\s+умничай|[😠😡🤬])",
    re.I,
)

_AUTHORITY_RE = re.compile(
    r"(?:нужно|лучше|потому\s+что|используй|поставь|проверь|работает\s+так|"
    r"дело\s+в|на\s+самом\s+деле|советую|решение|фиксит\w*|настрой\w*|"
    r"формул\w*|схем\w*|алгоритм\w*|принцип\w*|зависит\s+от|подтягивающ\w*|развяз\w*)",
    re.I,
)

_DOMAIN_PATTERNS: dict[str, re.Pattern[str]] = {
    "электроника": re.compile(
        r"(?:резистор\w*|транзистор\w*|конденсатор\w*|паяльн\w*|пайк\w*|осциллограф\w*|"
        r"плат[ауые]\b|микроконтроллер\w*|stm32|esp32|arduino|шим\b|pwm\b|вольт\w*|"
        r"ампер\w*|ом[аов]?\b|ком\b|диод\w*|схем[ауые]\b|датчик\w*|мультиметр\w*|пид\b|питани\w*)",
        re.I,
    ),
    "программирование": re.compile(
        r"(?:python|питон\w*|javascript|typescript|rust|sql(?:ite)?|docker|linux|git\b|"
        r"скрипт\w*|алгоритм\w*|рефакторинг\w*|депло\w*|сервер\w*|api\b|http\b|async\b|"
        r"функци\w*|класс[аов]?\b|баг[аиов]?\b|коммит\w*|ветк[аиу]\b|код[аеу]?\b|проши\w+)",
        re.I,
    ),
    "игры": re.compile(
        r"(?:майнкрафт\w*|minecraft|шахмат\w*|lichess|дебют\w*|эндшпил\w*|рокировк\w*|"
        r"tricky|трики|редстоун\w*|крафт\w*|ферм[ауы]\b|билд\w*|рейд\w*|босс\w*|спидран\w*|турнир\w*)",
        re.I,
    ),
    "музыка": re.compile(
        r"(?:гитар\w*|аккорд\w*|синтезатор\w*|микс\w*|сведени\w*|темп\b|ритм\w*|"
        r"вокал\w*|студи\w*|плагин\w*|ableton|мелоди\w*|нот[аы]\b|бас-?гитар\w*|компрессор\w*)",
        re.I,
    ),
    "наука": re.compile(
        r"(?:физик\w*|математик\w*|интеграл\w*|производн\w*|квант\w*|орбит\w*|"
        r"спектр\w*|хими\w*|термодинамик\w*|статистик\w*|теорем\w*|гипотез\w*|уравнени\w*|фотон\w*)",
        re.I,
    ),
    "кино_и_книги": re.compile(
        r"(?:фильм\w*|сериал\w*|книг\w*|сюжет\w*|режисс[её]р\w*|автор\w*|глав[ауы]\b|"
        r"сезон\w*|аниме|саундтрек\w*|концовк\w*|персонаж\w*)",
        re.I,
    ),
}

_MEME_STOP: frozenset[str] = frozenset(RECALL_STOP) | frozenset({
    "привет", "здаров", "пока", "спасибо", "спс", "пожалуйста", "сегодня", "вчера",
    "завтра", "кстати", "вообще", "просто", "можно", "нужно", "очень", "давай",
    "потом", "сейчас", "хорошо", "ладно", "понял", "поняла", "понятно", "конечно",
    "может", "знаю", "думаю", "работает", "сделать", "только", "здесь", "будет",
    "было", "были", "меня", "тебя", "него", "один", "если", "когда", "чтобы",
    "потому", "этого", "такой", "такое", "какой", "ребят", "ребята", "всем",
    "норм", "нормально", "точно", "вроде", "короче", "типа", "прямо", "реально",
    "круто", "класс", "ахах", "хаха", "ахаха", "лол", "кек", "хех", "супер",
    "согласен", "согласна", "отлично", "лучше", "хуже", "надо", "есть", "нету",
    "буду", "будем", "дела", "делаешь", "приветствую", "доброе", "утро", "вечер",
    "ночи", "спокойной", "тут", "там", "где", "куда", "откуда", "зачем", "почему",
    "сказал", "сказала", "говорит", "пишет", "написал", "написала", "видел", "видела",
})

_RELATION_RU: dict[str, str] = {
    "friend": "дружно",
    "banter": "подколы",
    "tense": "напряжённо",
    "acquaintance": "общаются",
}


def _clean_text(text: Any, limit: int = 240) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _clamp_affinity(val: float) -> float:
    return round(max(0.05, min(0.99, float(val))), 4)


def _detect_tone(text: str) -> str:
    norm = (text or "").lower().replace("ё", "е")
    tense_hits = len(_TENSE_RE.findall(norm))
    banter_hits = len(_BANTER_RE.findall(norm))
    warm_hits = len(_WARM_RE.findall(norm))
    if tense_hits > 0 and tense_hits >= warm_hits and tense_hits >= banter_hits:
        return "tense"
    if banter_hits > 0 and banter_hits >= warm_hits:
        return "banter"
    if warm_hits > 0:
        return "warm"
    return "neutral"


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            return dict(v) if isinstance(v, dict) else {}
        except ValueError:
            return {}
    return {}


def _parse_json_list(raw: Any, limit: int = MAX_MEMES) -> list[str]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            items = v if isinstance(v, list) else []
        except ValueError:
            items = []
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        c = _clean_text(it, 60)
        k = c.lower()
        if c and k not in seen:
            seen.add(k)
            out.append(c)
        if len(out) >= limit:
            break
    return out


class SocialGraph:
    """Групповой социальный граф и профиль чата без LLM-вызовов."""

    def __init__(self, store: Any, clock: Any, ident: Any = None):
        self.store = store
        self.clock = clock
        self.ident = ident
        self._names: dict[int, str] = {}
        # Внутрисессионные счётчики для детекции мемов, знатоков и атмосферы:
        self._term_counts: dict[tuple[int, int], dict[str, dict[str, Any]]] = {}
        self._expert_scores: dict[tuple[int, int], dict[tuple[int, str], int]] = {}
        self._tone_counts: dict[tuple[int, int], dict[str, int]] = {}

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _resolve_name(self, user_id: int) -> str:
        uid = int(user_id)
        if uid in self._names and self._names[uid]:
            return self._names[uid]
        if self.ident is not None and callable(getattr(self.ident, "name", None)):
            try:
                nm = str(self.ident.name(uid) or "").strip()
                if nm and nm != "кто-то":
                    self._names[uid] = nm
                    return nm
            except Exception:
                pass
        row_name = self.store.val("SELECT name FROM users WHERE id=?", uid)
        if row_name and str(row_name).strip():
            self._names[uid] = str(row_name).strip()
            return self._names[uid]
        disp = self.store.val("SELECT display FROM accounts WHERE user_id=? LIMIT 1", uid)
        if disp and str(disp).strip():
            self._names[uid] = str(disp).strip()
            return self._names[uid]
        return f"#{uid}"

    def _user_exists(self, user_id: int) -> bool:
        return bool(self.store.val("SELECT 1 FROM users WHERE id=?", int(user_id)))

    def _conv_exists(self, conv_id: int) -> bool:
        return bool(self.store.val("SELECT 1 FROM convs WHERE id=?", int(conv_id)))

    def _upsert_edge(
        self,
        iid: int,
        conv_id: int,
        u1: int,
        u2: int,
        tone: str,
        direct_reply: bool,
        t: float,
    ) -> dict[str, Any] | None:
        if u1 == u2 or u1 <= 0 or u2 <= 0:
            return None
        user_a, user_b = (u1, u2) if u1 < u2 else (u2, u1)
        if not (self._user_exists(user_a) and self._user_exists(user_b)):
            return None

        if direct_reply:
            delta_map = {"warm": 0.08, "banter": 0.06, "neutral": 0.04, "tense": -0.12}
        else:
            delta_map = {"warm": 0.03, "banter": 0.025, "neutral": 0.015, "tense": -0.05}
        delta = delta_map.get(tone, 0.015)

        existing = self.store.one(
            "SELECT * FROM social_edges WHERE instance_id=? AND conv_id=? AND user_a=? AND user_b=?",
            iid, conv_id, user_a, user_b,
        )
        if existing is not None:
            old_aff = float(existing["affinity"] if existing["affinity"] is not None else 0.5)
            old_inter = int(existing["interactions"] or 0)
            old_rel = str(existing["relation"] or "acquaintance")
            old_notes = str(existing["notes"] or "")
            new_aff = _clamp_affinity(old_aff + delta)
            new_inter = old_inter + 1
        else:
            old_rel = "acquaintance"
            old_notes = ""
            new_aff = _clamp_affinity(0.5 + delta)
            new_inter = 1

        if tone == "tense" and (new_aff < 0.45 or (old_rel == "tense" and new_aff < 0.55)):
            new_rel = "tense"
        elif new_aff < 0.35:
            new_rel = "tense"
        elif tone == "banter" and new_aff >= 0.45:
            new_rel = "banter"
        elif new_aff >= 0.64 and (new_inter >= 3 or tone == "warm"):
            new_rel = "banter" if (old_rel == "banter" and tone == "banter") else "friend"
        elif old_rel in ("banter", "friend") and new_aff >= 0.48:
            new_rel = old_rel
        else:
            new_rel = "acquaintance"

        note = old_notes
        if direct_reply and tone == "tense":
            note = "спорят в чате"
        elif direct_reply and tone == "banter":
            note = "часто подкалывают друг друга"
        elif direct_reply and tone == "warm" and new_aff >= 0.62:
            note = "поддерживают друг друга"

        if existing is not None:
            self.store.run(
                "UPDATE social_edges SET relation=?, affinity=?, interactions=?, notes=?, updated=? "
                "WHERE id=? AND instance_id=?",
                new_rel, new_aff, new_inter, note[:120], t, existing["id"], iid,
            )
            eid = int(existing["id"])
        else:
            eid = int(
                self.store.run(
                    "INSERT INTO social_edges("
                    "instance_id, conv_id, user_a, user_b, relation, affinity, interactions, notes, updated"
                    ") VALUES(?,?,?,?,?,?,?,?,?)",
                    iid, conv_id, user_a, user_b, new_rel, new_aff, new_inter, note[:120], t,
                )
            )
        return {
            "id": eid,
            "instance_id": iid,
            "conv_id": conv_id,
            "user_a": user_a,
            "user_b": user_b,
            "user_a_name": self._resolve_name(user_a),
            "user_b_name": self._resolve_name(user_b),
            "relation": new_rel,
            "affinity": new_aff,
            "interactions": new_inter,
            "notes": note[:120],
            "updated": t,
        }

    def _update_profile(
        self,
        iid: int,
        conv_id: int,
        user_id: int,
        user_name: str,
        text: str,
        tone: str,
        t: float,
    ) -> dict[str, Any]:
        key = (int(iid), int(conv_id))
        row = self.store.one(
            "SELECT * FROM group_profiles WHERE conv_id=? AND instance_id=?",
            conv_id, iid,
        )
        experts = _parse_json_dict(row.get("experts")) if row else {}
        memes = _parse_json_list(row.get("memes"), limit=MAX_MEMES) if row else []
        vibe = str(row.get("vibe") or "") if row else ""

        # 1. Трекинг повторяющихся канальных терминов / мемов.
        term_bag = self._term_counts.setdefault(key, {})
        norm_text_l = (text or "").lower().replace("ё", "е")
        found_candidates: list[tuple[str, str, int]] = []  # (norm_key, surface, boost)

        for m in _QUOTED_RE.findall(text or ""):
            clean = _clean_text(m, 40)
            nk = clean.lower().replace("ё", "е")
            if len(nk) >= 3 and nk not in _MEME_STOP:
                found_candidates.append((nk, clean, 2))

        for h in _HASHTAG_RE.findall(text or ""):
            clean = f"#{h}"
            nk = clean.lower().replace("ё", "е")
            found_candidates.append((nk, clean, 2))

        tokens_raw = _TOKEN_RE.findall(text or "")
        filtered: list[tuple[str, str]] = []
        for tok in tokens_raw:
            tl = tok.lower().replace("ё", "е")
            if len(tl) < 4 or tl.isdigit() or tl in _MEME_STOP:
                continue
            filtered.append((tl, tok))

        seen_in_msg: set[str] = set()
        # Биграммы (устойчивые двусловные выражения/мемы)
        for i in range(len(filtered) - 1):
            b_norm = f"{filtered[i][0]} {filtered[i + 1][0]}"
            b_surf = f"{filtered[i][1]} {filtered[i + 1][1]}"
            if b_norm not in seen_in_msg:
                seen_in_msg.add(b_norm)
                found_candidates.append((b_norm, b_surf, 1))
        # Отдельные характерные слова/термины (например, с дефисом или редкий сленг)
        for tl, surf in filtered:
            if tl not in seen_in_msg:
                seen_in_msg.add(tl)
                found_candidates.append((tl, surf, 1))

        meme_norms = {m.lower().replace("ё", "е") for m in memes}
        promoted_bigrams: set[str] = set()
        for nk, surf, boost in found_candidates:
            rec = term_bag.get(nk)
            if rec is None:
                rec = {"surface": surf, "count": 0, "users": set()}
                term_bag[nk] = rec
            rec["count"] += boost
            rec["users"].add(int(user_id))
            rec["surface"] = surf
            is_bigram = " " in nk
            threshold = 2 if (is_bigram and len(rec["users"]) >= 2) else MEME_MIN_COUNT
            if rec["count"] >= threshold:
                if is_bigram:
                    promoted_bigrams.add(nk)
                    if nk not in meme_norms:
                        memes.append(surf[:40])
                        meme_norms.add(nk)
                else:
                    # Не добавляем одиночное слово, если оно уже часть свежего мема-биграммы.
                    if any(nk in bg for bg in promoted_bigrams) or any(nk in mn and " " in mn for mn in meme_norms):
                        continue
                    if nk not in meme_norms:
                        memes.append(surf[:40])
                        meme_norms.add(nk)
        memes = memes[-MAX_MEMES:]

        # 2. Детекция знатоков по техническим/хобби доменам.
        exp_scores = self._expert_scores.setdefault(key, {})
        has_auth = bool(_AUTHORITY_RE.search(norm_text_l))
        domain_active = False
        for domain, pat in _DOMAIN_PATTERNS.items():
            hits = {m.lower() for m in pat.findall(norm_text_l)}
            if not hits:
                continue
            domain_active = True
            inc = min(3, len(hits))
            if has_auth or (len(hits) >= 2 and len(text or "") >= 40):
                inc += 1
            ek = (int(user_id), domain)
            new_score = exp_scores.get(ek, 0) + inc
            exp_scores[ek] = new_score
            if new_score >= EXPERT_THRESHOLD:
                cur_exp = experts.get(domain)
                cur_sc = int(cur_exp.get("score", 0)) if isinstance(cur_exp, dict) else 0
                if cur_exp is None or new_score >= cur_sc or (
                    isinstance(cur_exp, dict) and cur_exp.get("user_id") == int(user_id)
                ):
                    experts[domain] = {
                        "user_id": int(user_id),
                        "name": user_name or self._resolve_name(user_id),
                        "score": new_score,
                    }
        if len(experts) > MAX_EXPERTS:
            top_items = sorted(
                experts.items(),
                key=lambda kv: -(int(kv[1].get("score", 0)) if isinstance(kv[1], dict) else 0),
            )[:MAX_EXPERTS]
            experts = dict(top_items)

        # 3. Атмосфера (vibe) группы.
        tones = self._tone_counts.setdefault(key, {"banter": 0, "warm": 0, "tense": 0, "tech": 0, "neutral": 0})
        tones[tone] = tones.get(tone, 0) + 1
        if domain_active:
            tones["tech"] = tones.get("tech", 0) + 1
        total_t = sum(tones.get(k, 0) for k in ("banter", "warm", "tense", "neutral"))
        if total_t > 0:
            if tones["tense"] >= 2 and tones["tense"] / total_t >= 0.30:
                vibe = "напряжённый, спорят"
            elif tones["banter"] >= 2 and tones["banter"] >= tones["warm"]:
                vibe = "дружелюбный с подколами"
            elif tones["warm"] >= 2:
                vibe = "тёплый и поддерживающий"
            elif tones["tech"] >= 2:
                vibe = "деловой и увлечённый"
            elif not vibe:
                vibe = "спокойный болтливый"

        self.store.run(
            "INSERT INTO group_profiles(conv_id, instance_id, experts, memes, vibe, updated) "
            "VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(conv_id) DO UPDATE SET "
            "instance_id=excluded.instance_id, "
            "experts=excluded.experts, "
            "memes=excluded.memes, "
            "vibe=excluded.vibe, "
            "updated=excluded.updated",
            conv_id, iid,
            json.dumps(experts, ensure_ascii=False),
            json.dumps(memes, ensure_ascii=False),
            vibe[:120],
            t,
        )
        return {
            "conv_id": int(conv_id),
            "instance_id": int(iid),
            "experts": experts,
            "memes": memes,
            "vibe": vibe[:120],
            "updated": t,
        }

    def observe_group_message(
        self,
        iid: int,
        conv_id: int,
        user_id: int,
        user_name: str,
        text: str,
        reply_to_user_id: int | None = None,
        recent_speakers: Sequence[int] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Обновить социальные рёбра и профиль группы по одному сообщению (zero-LLM)."""
        t = self._now(now)
        uid = int(user_id)
        cid = int(conv_id)
        uname = _clean_text(user_name, 80)
        if uname:
            self._names[uid] = uname
        else:
            uname = self._resolve_name(uid)

        if not self._conv_exists(cid):
            return {"tone": "neutral", "edges_updated": [], "profile": self.group_profile(iid, cid)}

        clean_msg = _clean_text(text, 800)
        tone = _detect_tone(clean_msg)
        updated_edges: list[dict[str, Any]] = []

        reply_uid: int | None = None
        if reply_to_user_id is not None and not isinstance(reply_to_user_id, bool):
            try:
                reply_uid = int(reply_to_user_id)
            except (TypeError, ValueError):
                reply_uid = None

        if reply_uid is not None and reply_uid != uid:
            edge = self._upsert_edge(iid, cid, uid, reply_uid, tone=tone, direct_reply=True, t=t)
            if edge is not None:
                updated_edges.append(edge)

        seen_peers: set[int] = {uid}
        if reply_uid is not None:
            seen_peers.add(reply_uid)

        for raw_peer in list(recent_speakers or [])[-MAX_RECENT_WINDOW:]:
            if isinstance(raw_peer, bool) or raw_peer is None:
                continue
            try:
                peer_id = int(raw_peer)
            except (TypeError, ValueError):
                continue
            if peer_id in seen_peers:
                continue
            seen_peers.add(peer_id)
            edge = self._upsert_edge(iid, cid, uid, peer_id, tone=tone, direct_reply=False, t=t)
            if edge is not None:
                updated_edges.append(edge)

        profile = self._update_profile(iid, cid, uid, uname, clean_msg, tone, t)
        return {
            "tone": tone,
            "edges_updated": updated_edges,
            "profile": profile,
        }

    def observe_group_messages(
        self,
        iid: int,
        conv_id: int,
        messages: Sequence[dict[str, Any]],
        now: float | None = None,
    ) -> dict[str, Any]:
        """Контрактный метод `SocialGraphProto.observe_group_messages`: пакетная обработка сообщений."""
        t_default = self._now(now)
        recent: list[int] = []
        processed = 0
        last_profile = self.group_profile(iid, conv_id)
        all_edges: list[dict[str, Any]] = []

        for m in messages or []:
            if not isinstance(m, dict):
                continue
            raw_uid = m.get("user_id")
            if raw_uid is None or isinstance(raw_uid, bool):
                continue
            try:
                uid = int(raw_uid)
            except (TypeError, ValueError):
                continue
            uname = str(m.get("user_name") or m.get("author") or m.get("name") or "")
            txt = str(m.get("text") or m.get("content") or "")
            reply_to = m.get("reply_to_user_id")
            ts = m.get("ts")
            msg_now = float(ts) if ts is not None else t_default
            res = self.observe_group_message(
                iid, conv_id, uid, uname, txt,
                reply_to_user_id=reply_to,
                recent_speakers=recent[-MAX_RECENT_WINDOW:],
                now=msg_now,
            )
            processed += 1
            all_edges.extend(res["edges_updated"])
            last_profile = res["profile"]
            if not recent or recent[-1] != uid:
                recent.append(uid)

        return {
            "processed": processed,
            "edges_updated": all_edges,
            "profile": last_profile,
        }

    def _enrich_edge(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["user_a"] = int(d["user_a"])
        d["user_b"] = int(d["user_b"])
        d["user_a_name"] = self._resolve_name(d["user_a"])
        d["user_b_name"] = self._resolve_name(d["user_b"])
        d["affinity"] = round(float(d.get("affinity") or 0.5), 4)
        d["interactions"] = int(d.get("interactions") or 0)
        return d

    def edges_for(
        self,
        iid: int,
        conv_id: int,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Вернуть социальные рёбра для указанной группы с именами участников."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM social_edges WHERE instance_id=? AND conv_id=? "
            "ORDER BY interactions DESC, affinity DESC, updated DESC LIMIT ?",
            iid, int(conv_id), lim,
        )
        return [self._enrich_edge(r) for r in rows]

    def group_profile(self, iid: int, conv_id: int) -> dict[str, Any]:
        """Вернуть профиль группы (`experts`, `memes`, `vibe`)."""
        row = self.store.one(
            "SELECT * FROM group_profiles WHERE conv_id=? AND instance_id=?",
            int(conv_id), iid,
        )
        if row is None:
            return {
                "conv_id": int(conv_id),
                "instance_id": int(iid),
                "experts": {},
                "memes": [],
                "vibe": "",
                "updated": 0.0,
            }
        return {
            "conv_id": int(row["conv_id"]),
            "instance_id": int(row["instance_id"]),
            "experts": _parse_json_dict(row.get("experts")),
            "memes": _parse_json_list(row.get("memes"), limit=MAX_MEMES),
            "vibe": str(row.get("vibe") or ""),
            "updated": float(row.get("updated") or 0.0),
        }

    def render_group_prompt(
        self,
        iid: int,
        conv_id: int,
        speakers: Sequence[Any] | None = None,
        max_chars: int = 300,
    ) -> str:
        """Компактный русский блок социального контекста для группового чата."""
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        profile = self.group_profile(iid, conv_id)
        edges = self.edges_for(iid, conv_id, limit=12)
        if not edges and not profile["vibe"] and not profile["experts"] and not profile["memes"]:
            return ""

        speaker_ids: set[int] = set()
        speaker_names: set[str] = set()
        for sp in speakers or []:
            if isinstance(sp, int) and not isinstance(sp, bool):
                speaker_ids.add(sp)
            elif isinstance(sp, str) and sp.strip():
                speaker_names.add(sp.strip().lower())

        if speaker_ids or speaker_names:
            def _edge_prio(e: dict[str, Any]) -> tuple[int, int, float]:
                hit = (
                    (1 if e["user_a"] in speaker_ids or e["user_a_name"].lower() in speaker_names else 0)
                    + (1 if e["user_b"] in speaker_ids or e["user_b_name"].lower() in speaker_names else 0)
                )
                return (-hit, -int(e["interactions"]), -float(e["affinity"]))
            edges.sort(key=_edge_prio)

        parts: list[str] = []
        if profile["vibe"]:
            parts.append(f"атмосфера — {profile['vibe']}")

        if edges:
            e_chunks: list[str] = []
            for e in edges[:3]:
                rel_ru = _RELATION_RU.get(e["relation"], e["relation"])
                e_chunks.append(f"{e['user_a_name']}↔{e['user_b_name']} ({rel_ru})")
            parts.append("связи: " + ", ".join(e_chunks))

        if profile["experts"]:
            ex_chunks: list[str] = []
            for dom, info in list(profile["experts"].items())[:3]:
                nm = info.get("name") if isinstance(info, dict) else str(info)
                if nm:
                    ex_chunks.append(f"{dom} — {nm}")
            if ex_chunks:
                parts.append("знатоки: " + ", ".join(ex_chunks))

        if profile["memes"]:
            parts.append("словечки чата: " + ", ".join(profile["memes"][-3:]))

        if not parts:
            return ""

        prefix = "КОНТЕКСТ ГРУППЫ: "
        text = prefix + "; ".join(parts) + "."
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.") + "…"
        return text

    def render_prompt(
        self,
        iid: int,
        conv_id: int,
        active_user_ids: Sequence[int] | None = None,
        max_chars: int = 280,
    ) -> str:
        """Алиас контракта `SocialGraphProto.render_prompt` -> `render_group_prompt`."""
        return self.render_group_prompt(
            iid, conv_id, speakers=active_user_ids, max_chars=max_chars,
        )

    def snapshot(self, iid: int, conv_id: int | None = None) -> dict[str, Any]:
        """Снимок социального графа (рёбра с именами + профили групп) для Пульта и отладки."""
        if conv_id is not None:
            cid = int(conv_id)
            edges = self.edges_for(iid, cid, limit=50)
            prof = self.group_profile(iid, cid)
            has_prof = bool(prof["updated"] or prof["vibe"] or prof["experts"] or prof["memes"])
            return {
                "edges": edges,
                "profiles": [prof] if has_prof else [],
            }

        edge_rows = self.store.all(
            "SELECT * FROM social_edges WHERE instance_id=? "
            "ORDER BY conv_id ASC, interactions DESC, affinity DESC LIMIT 100",
            iid,
        )
        prof_rows = self.store.all(
            "SELECT * FROM group_profiles WHERE instance_id=? ORDER BY updated DESC LIMIT 20",
            iid,
        )
        profiles = [
            {
                "conv_id": int(r["conv_id"]),
                "instance_id": int(r["instance_id"]),
                "experts": _parse_json_dict(r.get("experts")),
                "memes": _parse_json_list(r.get("memes"), limit=MAX_MEMES),
                "vibe": str(r.get("vibe") or ""),
                "updated": float(r.get("updated") or 0.0),
            }
            for r in prof_rows
        ]
        return {
            "edges": [self._enrich_edge(r) for r in edge_rows],
            "profiles": profiles,
        }
