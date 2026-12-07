"""ProspectiveMemory: проспективная память, временные ритмы общения и важные даты Пур.

Реализует:
- хранение и валидацию элементов в таблице `prospective_items` с видами
  `rhythm`, `anniversary`, `recurring_plan`, `reminder` и расписаниями
  (`weekdays` + `hour_start`/`hour_end`, `month`/`day`, `interval_days`, разовый `due_ts`);
- точный расчёт `next_due` в локальном часовом поясе часов (`Clock` / `FakeClock`)
  и перевод на следующий цикл при `mark_triggered(...)`;
- детерминированный zero-LLM майнер ритмов `detect_rhythms(...)` по последним 30 дням
  DM-сообщений `messages(role='user')` (выделение пиковых окон активности и тихих рабочих
  слотов при >= 20 сообщениях + автосоздание/обновление годовщины знакомства из самого раннего
  сообщения или `users.created`);
- выборку наступающих событий `due_items` / `due` и компактный блок `render_prompt`
  для системного промпта (годовщины в ближайшие 48ч и активные прямо сейчас ритмы/планы).
"""
from __future__ import annotations

import calendar
import json
import logging
import math
from datetime import datetime, timedelta
from typing import Any

from ..repeats import norm as norm_text
from ..textutil import WEEKDAYS, day_label
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.prospective")

VALID_KINDS: frozenset[str] = frozenset({"rhythm", "anniversary", "recurring_plan", "reminder"})
VALID_STATUSES: frozenset[str] = frozenset({"active", "paused", "done", "archived"})

RHYTHM_LOOKBACK_DAYS = 30
RHYTHM_MIN_MESSAGES = 20
ANNIVERSARY_PROMPT_WINDOW_SEC = 48.0 * 3600.0
DEFAULT_DUE_WINDOW_SEC = 3600.0

_KIND_LABELS_RU: dict[str, str] = {
    "rhythm": "ритм",
    "anniversary": "годовщина",
    "recurring_plan": "план",
    "reminder": "напоминание",
}


def _clean_text(val: Any, limit: int = 180) -> str:
    return " ".join(str(val or "").split()).strip()[:limit]


def _norm_title(title: str) -> str:
    n = norm_text(title or "")
    if n:
        return n[:160]
    return " ".join(str(title or "").strip().lower().replace("ё", "е").split())[:160]


def _clamp_conf(val: Any, default: float = 0.6) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return default
        f = float(val)
        if not math.isfinite(f):
            return default
        return round(max(0.05, min(1.0, f)), 4)
    except (TypeError, ValueError):
        return default


def _parse_int(val: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"invalid {name}: {val!r}")
    try:
        n = int(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {name}: {val!r}") from exc
    if n < lo or n > hi:
        raise ValueError(f"{name} out of range [{lo}, {hi}]: {n}")
    return n


def validate_schedule(schedule: dict[str, Any] | None, kind: str = "rhythm") -> dict[str, Any]:
    """Провалидировать и нормализовать расписание проспективного элемента."""
    if schedule is None:
        return {}
    if not isinstance(schedule, dict):
        raise ValueError("schedule must be a dict or None")

    out: dict[str, Any] = {}

    # 1. Ежегодная дата (month, day).
    if "month" in schedule or "day" in schedule:
        month = _parse_int(schedule.get("month"), "month", 1, 12)
        # Используем високосный 2024 год для проверки допустимого числа дней (разрешаем 29 февраля).
        max_day = calendar.monthrange(2024, month)[1]
        day = _parse_int(schedule.get("day"), "day", 1, max_day)
        hour = _parse_int(schedule.get("hour", 10), "hour", 0, 23)
        minute = _parse_int(schedule.get("minute", 0), "minute", 0, 59)
        out["month"] = month
        out["day"] = day
        out["hour"] = hour
        out["minute"] = minute
        if schedule.get("origin_year") is not None:
            out["origin_year"] = _parse_int(schedule.get("origin_year"), "origin_year", 1970, 2200)

    # 2. Еженедельное временное окно (weekdays, hour_start, hour_end).
    if "weekdays" in schedule or "hour_start" in schedule or "hour_end" in schedule:
        raw_wd = schedule.get("weekdays")
        if raw_wd is None:
            weekdays = [0, 1, 2, 3, 4, 5, 6]
        elif isinstance(raw_wd, (list, tuple, set)):
            weekdays = sorted({_parse_int(w, "weekday", 0, 6) for w in raw_wd})
            if not weekdays:
                raise ValueError("weekdays must not be empty")
        else:
            raise ValueError("weekdays must be a sequence of ints 0..6")

        hs = _parse_int(schedule.get("hour_start", 10), "hour_start", 0, 23)
        default_he = min(24, hs + 1)
        he = _parse_int(schedule.get("hour_end", default_he), "hour_end", 0, 24)
        minute = _parse_int(schedule.get("minute", 0), "minute", 0, 59)
        out["weekdays"] = weekdays
        out["hour_start"] = hs
        out["hour_end"] = he
        out["minute"] = minute
        if "mode" in schedule:
            mode = str(schedule.get("mode") or "active").strip().lower()
            if mode not in ("active", "quiet"):
                raise ValueError(f"invalid schedule mode: {mode!r}")
            out["mode"] = mode

    # 3. Периодический интервал (interval_days).
    if "interval_days" in schedule:
        raw_iv = schedule.get("interval_days")
        if isinstance(raw_iv, bool) or raw_iv is None:
            raise ValueError(f"invalid interval_days: {raw_iv!r}")
        try:
            iv = float(raw_iv)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid interval_days: {raw_iv!r}") from exc
        if not math.isfinite(iv) or iv <= 0.0 or iv > 3650.0:
            raise ValueError(f"interval_days out of range (0, 3650]: {iv}")
        out["interval_days"] = round(iv, 4)
        if "hour" in schedule:
            out["hour"] = _parse_int(schedule.get("hour"), "hour", 0, 23)
        if "minute" in schedule:
            out["minute"] = _parse_int(schedule.get("minute"), "minute", 0, 59)

    # 4. Разовая отметка времени (due_ts).
    if "due_ts" in schedule and schedule["due_ts"] is not None:
        raw_ts = schedule["due_ts"]
        if isinstance(raw_ts, bool):
            raise ValueError("invalid due_ts")
        try:
            dts = float(raw_ts)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid due_ts: {raw_ts!r}") from exc
        if not math.isfinite(dts) or dts <= 0.0:
            raise ValueError(f"due_ts must be positive: {dts}")
        out["due_ts"] = dts

    # Проверка, что при непустом словаре был передан хотя бы один известный ключ расписания.
    if schedule and not out:
        raise ValueError(f"unsupported schedule keys for kind={kind!r}: {sorted(schedule.keys())}")

    return out


def _safe_date_dt(year: int, month: int, day: int, hour: int, minute: int, tzinfo: Any) -> datetime:
    max_d = calendar.monthrange(year, month)[1]
    return datetime(year, month, min(day, max_d), hour, minute, tzinfo=tzinfo)


def compute_next_due(
    schedule: dict[str, Any],
    now_dt: datetime,
    *,
    after_trigger: bool = False,
) -> float | None:
    """Вычислить ближайший `next_due` timestamp по расписанию относительно `now_dt`."""
    if not isinstance(schedule, dict) or not schedule:
        return None

    # 1. Ежегодная дата (month, day).
    if "month" in schedule and "day" in schedule:
        month = int(schedule["month"])
        day = int(schedule["day"])
        hour = int(schedule.get("hour", 10))
        minute = int(schedule.get("minute", 0))
        cand = _safe_date_dt(now_dt.year, month, day, hour, minute, now_dt.tzinfo)
        if after_trigger:
            if cand <= now_dt + timedelta(hours=24):
                cand = _safe_date_dt(now_dt.year + 1, month, day, hour, minute, now_dt.tzinfo)
            return cand.timestamp()
        # Если дата сегодня уже прошла больше часа назад — планируем на следующий год.
        if cand < now_dt - timedelta(hours=1):
            cand = _safe_date_dt(now_dt.year + 1, month, day, hour, minute, now_dt.tzinfo)
        return cand.timestamp()

    # 2. Еженедельное окно (weekdays, hour_start, hour_end).
    if "weekdays" in schedule and "hour_start" in schedule:
        wset = {int(w) for w in schedule["weekdays"]}
        hs = int(schedule["hour_start"])
        he = int(schedule.get("hour_end", min(24, hs + 1)))
        minute = int(schedule.get("minute", 0))
        span_h = (he - hs) if he > hs else (24 - hs + he)
        span_h = max(1, span_h)

        for offset in range(0, 9):
            d = (now_dt + timedelta(days=offset)).date()
            if d.weekday() not in wset:
                continue
            start_dt = datetime(d.year, d.month, d.day, hs, minute, tzinfo=now_dt.tzinfo)
            end_dt = start_dt + timedelta(hours=span_h)
            if after_trigger:
                # Пропускаем текущее / только что сработавшее окно (в т.ч. досрочный триггер в window_sec).
                if start_dt <= now_dt + timedelta(hours=2) or (start_dt <= now_dt < end_dt):
                    continue
                return start_dt.timestamp()
            else:
                if start_dt <= now_dt < end_dt:
                    return start_dt.timestamp()
                if start_dt >= now_dt:
                    return start_dt.timestamp()
        return None

    # 3. Интервальное расписание (interval_days).
    if "interval_days" in schedule:
        iv_days = float(schedule["interval_days"])
        delta = timedelta(days=iv_days)
        if after_trigger:
            target = now_dt + delta
            if "hour" in schedule:
                target = target.replace(
                    hour=int(schedule["hour"]),
                    minute=int(schedule.get("minute", 0)),
                    second=0,
                    microsecond=0,
                )
                if target <= now_dt:
                    target = target + delta
            return target.timestamp()
        if "due_ts" in schedule:
            return float(schedule["due_ts"])
        if "hour" in schedule:
            cand = now_dt.replace(
                hour=int(schedule["hour"]),
                minute=int(schedule.get("minute", 0)),
                second=0,
                microsecond=0,
            )
            if cand < now_dt:
                cand = cand + delta
            return cand.timestamp()
        return (now_dt + delta).timestamp()

    # 4. Разовое напоминание по due_ts.
    if "due_ts" in schedule:
        return None if after_trigger else float(schedule["due_ts"])

    return None


def _is_window_active_now(schedule: dict[str, Any], now_dt: datetime) -> bool:
    if not isinstance(schedule, dict) or "weekdays" not in schedule or "hour_start" not in schedule:
        return False
    wset = {int(w) for w in schedule["weekdays"]}
    hs = int(schedule["hour_start"])
    he = int(schedule.get("hour_end", min(24, hs + 1)))
    if he > hs:
        return now_dt.weekday() in wset and hs <= now_dt.hour < he
    # Переход через полночь (например, 22..02).
    if now_dt.weekday() in wset and now_dt.hour >= hs:
        return True
    prev_wd = (now_dt.weekday() - 1) % 7
    if prev_wd in wset and now_dt.hour < he:
        return True
    return False


def _slot_label_ru(hour_start: int) -> str:
    if 6 <= hour_start <= 11:
        return "утром"
    if 12 <= hour_start <= 17:
        return "днём"
    if 18 <= hour_start <= 22:
        return "вечером"
    return "ночью"


def _days_label_ru(weekdays: list[int]) -> str:
    ws = sorted(set(weekdays))
    if ws == [0, 1, 2, 3, 4]:
        return "по будням"
    if ws == [5, 6]:
        return "по выходным"
    if ws == [0, 1, 2, 3, 4, 5, 6]:
        return "ежедневно"
    names = [WEEKDAYS[w] for w in ws if 0 <= w < 7]
    return ", ".join(names[:3])


class ProspectiveMemory:
    """Проспективная память: ритмы общения, годовщины, регулярные планы и напоминания."""

    def __init__(self, store: Any, clock: Any):
        self.store = store
        self.clock = clock

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["id"] = int(d["id"])
        d["instance_id"] = int(d["instance_id"])
        d["user_id"] = int(d["user_id"]) if d.get("user_id") is not None else None
        raw_sched = d.get("schedule")
        if isinstance(raw_sched, dict):
            d["schedule"] = raw_sched
        elif isinstance(raw_sched, str) and raw_sched.strip():
            try:
                parsed = json.loads(raw_sched)
                d["schedule"] = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                d["schedule"] = {}
        else:
            d["schedule"] = {}
        d["confidence"] = round(float(d.get("confidence") or 0.6), 4)
        d["last_triggered"] = float(d.get("last_triggered") or 0.0)
        d["next_due"] = float(d["next_due"]) if d.get("next_due") is not None else None
        d["created"] = float(d.get("created") or 0.0)
        d["updated"] = float(d.get("updated") or 0.0)
        return d

    def upsert(
        self,
        iid: int,
        title: str,
        kind: str = "rhythm",
        schedule: dict[str, Any] | None = None,
        next_due: float | None = None,
        user_id: int | None = None,
        confidence: float = 0.6,
        source: str = "auto",
        now: float | None = None,
    ) -> int:
        """Создать или обновить элемент проспективной памяти в `prospective_items`."""
        k = str(kind or "").strip().lower()
        if k not in VALID_KINDS:
            raise ValueError(f"invalid prospective kind: {kind!r}; expected one of {sorted(VALID_KINDS)}")

        clean_title = _clean_text(title, 180)
        nt = _norm_title(clean_title)
        if not clean_title or not nt:
            return 0

        sched = validate_schedule(schedule, kind=k)
        t = self._now(now)
        now_dt = self.clock.local(t)

        eff_due: float | None
        if next_due is not None:
            eff_due = float(next_due)
        else:
            eff_due = compute_next_due(sched, now_dt, after_trigger=False)

        conf = _clamp_conf(confidence, 0.6)
        src = _clean_text(source or "auto", 40).lower() or "auto"
        uid = int(user_id) if user_id is not None else None
        sched_json = json.dumps(sched, ensure_ascii=False)

        existing = self.store.one(
            "SELECT * FROM prospective_items WHERE instance_id=? AND kind=? AND norm_title=?",
            int(iid), k, nt,
        )
        if existing is not None:
            final_uid = uid if uid is not None else existing.get("user_id")
            final_due = eff_due if eff_due is not None else existing.get("next_due")
            self.store.run(
                "UPDATE prospective_items SET user_id=?, title=?, schedule=?, confidence=?, "
                "next_due=?, status='active', source=?, updated=? "
                "WHERE id=? AND instance_id=?",
                final_uid, clean_title, sched_json, conf, final_due, src, t,
                existing["id"], int(iid),
            )
            return int(existing["id"])

        item_id = self.store.run(
            "INSERT INTO prospective_items("
            "instance_id, user_id, kind, title, norm_title, schedule, confidence, "
            "last_triggered, next_due, status, source, created, updated"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            int(iid), uid, k, clean_title, nt, sched_json, conf,
            0.0, eff_due, "active", src, t, t,
        )
        return int(item_id)

    def add_item(
        self,
        iid: int,
        title: str,
        kind: str = "rhythm",
        schedule: dict[str, Any] | None = None,
        user_id: int | None = None,
        confidence: float = 0.7,
        source: str = "chat",
        now: float | None = None,
        *,
        next_due: float | None = None,
    ) -> int:
        """Добавить или обновить элемент проспективной памяти (фасад над `upsert`)."""
        return self.upsert(
            iid,
            title,
            kind=kind,
            schedule=schedule,
            next_due=next_due,
            user_id=user_id,
            confidence=confidence,
            source=source,
            now=now,
        )

    def _resolve_owner_uid(self, iid: int, user_id: int | None) -> int | None:
        if user_id is not None:
            return int(user_id)
        owner = self.store.val("SELECT owner_id FROM instances WHERE id=?", int(iid))
        if owner is not None:
            return int(owner)
        dm_uid = self.store.val(
            "SELECT user_id FROM convs WHERE instance_id=? AND kind='dm' AND user_id IS NOT NULL "
            "ORDER BY id ASC LIMIT 1",
            int(iid),
        )
        return int(dm_uid) if dm_uid is not None else None

    def detect_rhythms(
        self,
        iid: int,
        user_id: int | None = None,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Чистый zero-LLM майнер ритмов по последним 30 дням DM-сообщений и годовщине знакомства."""
        if self.store is None or not is_agi_enabled(self.store, "agi.prospective"):
            return []

        t = self._now(now)
        since = t - RHYTHM_LOOKBACK_DAYS * 86400.0
        target_uid = self._resolve_owner_uid(iid, user_id)

        if user_id is not None:
            rows = self.store.all(
                "SELECT m.ts FROM messages m "
                "JOIN convs c ON c.id = m.conv_id "
                "WHERE c.instance_id=? AND c.kind='dm' AND m.role='user' "
                "AND (m.user_id=? OR c.user_id=?) AND m.ts>=? AND m.ts<=? "
                "ORDER BY m.ts ASC",
                int(iid), int(user_id), int(user_id), since, t,
            )
        else:
            rows = self.store.all(
                "SELECT m.ts FROM messages m "
                "JOIN convs c ON c.id = m.conv_id "
                "WHERE c.instance_id=? AND c.kind='dm' AND m.role='user' "
                "AND m.ts>=? AND m.ts<=? "
                "ORDER BY m.ts ASC",
                int(iid), since, t,
            )

        detected_ids: list[int] = []

        # (a) Активные окна по дням/часам и тихие рабочие часы при >= 20 сообщениях.
        total = len(rows)
        if total >= RHYTHM_MIN_MESSAGES:
            dts = [self.clock.local(float(r["ts"])) for r in rows if r.get("ts") is not None]
            total = len(dts)

        if total >= RHYTHM_MIN_MESSAGES:
            # Считаем распределение по часам и 3-часовым окнам [h0, h0+3).
            hour_buckets: list[list[int]] = [[] for _ in range(24)]  # hour -> list of weekdays
            weekday_set: set[int] = set()
            work_msgs = 0
            non_work_msgs = 0

            for dt in dts:
                wd = dt.weekday()
                hr = dt.hour
                hour_buckets[hr].append(wd)
                if wd < 5:
                    weekday_set.add(wd)
                if wd < 5 and 9 <= hr < 18:
                    work_msgs += 1
                else:
                    non_work_msgs += 1

            best_h0 = 0
            best_cnt = -1
            best_wds: list[int] = []
            for h0 in range(0, 22):
                wds: list[int] = []
                for h in range(h0, h0 + 3):
                    wds.extend(hour_buckets[h])
                if len(wds) > best_cnt:
                    best_cnt = len(wds)
                    best_h0 = h0
                    best_wds = wds

            if best_cnt >= max(6, int(0.30 * total)):
                wd_counts = {w: best_wds.count(w) for w in range(7)}
                weekday_hits = sum(wd_counts[w] for w in range(5))
                weekend_hits = sum(wd_counts[w] for w in (5, 6))
                distinct_wd = [w for w in range(7) if wd_counts[w] >= 1]
                distinct_workdays = [w for w in range(5) if wd_counts[w] >= 1]

                if weekday_hits >= 0.75 * best_cnt and len(distinct_workdays) >= 2:
                    active_days = [0, 1, 2, 3, 4]
                elif weekend_hits >= 0.75 * best_cnt:
                    active_days = [5, 6]
                elif len(distinct_wd) >= 5:
                    active_days = [0, 1, 2, 3, 4, 5, 6]
                else:
                    active_days = distinct_wd or [0, 1, 2, 3, 4, 5, 6]

                h1 = best_h0 + 3
                day_lbl = _days_label_ru(active_days)
                slot_lbl = _slot_label_ru(best_h0)
                title = f"Активное общение {day_lbl} {slot_lbl} ({best_h0:02d}:00–{h1:02d}:00)"
                conf = min(0.95, round(0.50 + 0.45 * (best_cnt / total), 3))
                rid = self.upsert(
                    iid,
                    title,
                    kind="rhythm",
                    schedule={
                        "weekdays": active_days,
                        "hour_start": best_h0,
                        "hour_end": h1,
                        "mode": "active",
                    },
                    user_id=target_uid,
                    confidence=conf,
                    source="auto",
                    now=t,
                )
                if rid:
                    detected_ids.append(rid)

            # Тихие рабочие часы по будням (09:00–18:00), если там <= 10% сообщений.
            work_ratio = work_msgs / total
            if len(weekday_set) >= 3 and non_work_msgs >= 12 and work_ratio <= 0.10:
                q_conf = min(0.90, round(0.55 + 0.35 * (1.0 - work_ratio), 3))
                qid = self.upsert(
                    iid,
                    "Тихие рабочие часы по будням (09:00–18:00)",
                    kind="rhythm",
                    schedule={
                        "weekdays": [0, 1, 2, 3, 4],
                        "hour_start": 9,
                        "hour_end": 18,
                        "mode": "quiet",
                    },
                    user_id=target_uid,
                    confidence=q_conf,
                    source="auto",
                    now=t,
                )
                if qid:
                    detected_ids.append(qid)

        # (b) Годовщина первого знакомства: самое раннее DM-сообщение или users.created.
        if user_id is not None:
            first_msg_ts = self.store.val(
                "SELECT MIN(m.ts) FROM messages m "
                "JOIN convs c ON c.id = m.conv_id "
                "WHERE c.instance_id=? AND c.kind='dm' AND (m.user_id=? OR c.user_id=?) AND m.ts>0",
                int(iid), int(user_id), int(user_id),
            )
        else:
            first_msg_ts = self.store.val(
                "SELECT MIN(m.ts) FROM messages m "
                "JOIN convs c ON c.id = m.conv_id "
                "WHERE c.instance_id=? AND c.kind='dm' AND m.ts>0",
                int(iid),
            )

        first_ts: float | None = float(first_msg_ts) if first_msg_ts is not None else None
        if first_ts is None and target_uid is not None:
            u_created = self.store.val("SELECT created FROM users WHERE id=?", int(target_uid))
            if u_created is not None and float(u_created) > 0:
                first_ts = float(u_created)
        if first_ts is None:
            inst_created = self.store.val("SELECT created FROM instances WHERE id=?", int(iid))
            if inst_created is not None and float(inst_created) > 0:
                first_ts = float(inst_created)

        if first_ts is not None and first_ts > 0:
            first_dt = self.clock.local(first_ts)
            aid = self.upsert(
                iid,
                "Годовщина знакомства",
                kind="anniversary",
                schedule={
                    "month": first_dt.month,
                    "day": first_dt.day,
                    "hour": 10,
                    "minute": 0,
                    "origin_year": first_dt.year,
                },
                user_id=target_uid,
                confidence=0.95,
                source="auto",
                now=t,
            )
            if aid:
                detected_ids.append(aid)

        out: list[dict[str, Any]] = []
        for item_id in detected_ids:
            row = self.store.one(
                "SELECT * FROM prospective_items WHERE id=? AND instance_id=?",
                item_id, int(iid),
            )
            if row is not None:
                out.append(self._row_to_dict(row))
        return out

    def due_items(
        self,
        iid: int,
        now: float | None = None,
        window_sec: float = DEFAULT_DUE_WINDOW_SEC,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Вернуть активные элементы, срок которых наступил или наступит в пределах `window_sec`."""
        lim = max(0, int(limit))
        if lim == 0 or self.store is None or not is_agi_enabled(self.store, "agi.prospective"):
            return []
        t = self._now(now)
        horizon = t + max(0.0, float(window_sec))
        rows = self.store.all(
            "SELECT * FROM prospective_items "
            "WHERE instance_id=? AND status='active' AND next_due IS NOT NULL AND next_due<=? "
            "ORDER BY next_due ASC, confidence DESC, id ASC LIMIT ?",
            int(iid), horizon, lim,
        )
        return [self._row_to_dict(r) for r in rows]

    def due(
        self,
        iid: int,
        now: float | None = None,
        limit: int = 5,
        window_sec: float = DEFAULT_DUE_WINDOW_SEC,
    ) -> list[dict[str, Any]]:
        """Совместимый с `ProspectiveMemoryProto.due` фасад над `due_items`."""
        return self.due_items(iid, now=now, window_sec=window_sec, limit=limit)

    def mark_triggered(
        self,
        iid: int,
        item_id: int,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Отметить срабатывание элемента и перевести `next_due` на следующий цикл (или закрыть разовый)."""
        row = self.store.one(
            "SELECT * FROM prospective_items WHERE id=? AND instance_id=?",
            int(item_id), int(iid),
        )
        if row is None:
            return None

        t = self._now(now)
        now_dt = self.clock.local(t)
        item = self._row_to_dict(row)
        sched = item["schedule"]
        new_next_due = compute_next_due(sched, now_dt, after_trigger=True)

        new_status = str(item.get("status") or "active")
        if new_next_due is None and item["kind"] == "reminder":
            new_status = "done"

        self.store.run(
            "UPDATE prospective_items SET last_triggered=?, next_due=?, status=?, updated=? "
            "WHERE id=? AND instance_id=?",
            t, new_next_due, new_status, t, int(item_id), int(iid),
        )
        updated = self.store.one(
            "SELECT * FROM prospective_items WHERE id=? AND instance_id=?",
            int(item_id), int(iid),
        )
        return self._row_to_dict(updated) if updated is not None else None

    def render_prompt(
        self,
        iid: int,
        now: float | None = None,
        max_chars: int = 240,
    ) -> str:
        """Компактная подсказка: приближающиеся в 48ч годовщины и активные сейчас ритмы/планы."""
        budget = max(0, int(max_chars))
        if budget < 30 or self.store is None or not is_agi_enabled(self.store, "agi.prospective"):
            return ""

        t = self._now(now)
        now_dt = self.clock.local(t)
        rows = self.store.all(
            "SELECT * FROM prospective_items WHERE instance_id=? AND status='active' "
            "ORDER BY CASE kind WHEN 'anniversary' THEN 0 WHEN 'reminder' THEN 1 "
            "WHEN 'recurring_plan' THEN 2 ELSE 3 END, confidence DESC, id ASC LIMIT 30",
            int(iid),
        )
        if not rows:
            return ""

        entries: list[str] = []
        for r in rows:
            item = self._row_to_dict(r)
            kind = item["kind"]
            sched = item["schedule"]
            nd = item["next_due"]
            lbl = _KIND_LABELS_RU.get(kind, kind)

            if kind == "anniversary" and nd is not None:
                delta_sec = nd - t
                if -6.0 * 3600.0 <= delta_sec <= ANNIVERSARY_PROMPT_WINDOW_SEC:
                    due_dt = self.clock.local(nd)
                    if due_dt.date() == now_dt.date():
                        when = "сегодня"
                    elif due_dt.date() == (now_dt + timedelta(days=1)).date():
                        when = "завтра"
                    else:
                        when = day_label(due_dt)
                    origin_y = sched.get("origin_year")
                    years_s = ""
                    if isinstance(origin_y, int) and due_dt.year > origin_y:
                        years_s = f", {due_dt.year - origin_y} г."
                    entries.append(f"- [{lbl}] {item['title']} ({when}{years_s})")
                continue

            if _is_window_active_now(sched, now_dt):
                entries.append(f"- [{lbl}] {item['title']} (сейчас)")
                continue

            if kind in ("recurring_plan", "reminder") and nd is not None:
                delta_sec = nd - t
                short_win = "hour_start" in sched and "hour_end" in sched and (int(sched["hour_end"]) - int(sched["hour_start"])) <= 4
                win_lim = 6.0 * 3600.0 if (kind == "recurring_plan" and short_win) else 7.0 * 86400.0
                if -3600.0 <= delta_sec <= win_lim:
                    due_dt = self.clock.local(nd)
                    days_d = (due_dt.date() - now_dt.date()).days
                    if days_d <= 0:
                        when_s = f"{due_dt:%H:%M}"
                    elif days_d == 1:
                        when_s = f"завтра {due_dt:%H:%M}"
                    else:
                        wd_ru = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[due_dt.weekday()]
                        when_s = f"{wd_ru} {due_dt:%d.%m}"
                    entries.append(f"- [{lbl}] {item['title']} ({when_s})")

        if not entries:
            return ""

        header = "РИТМЫ И ДАТЫ:"
        lines = [header]
        used = len(header)
        for line in entries:
            if used + 1 + len(line) <= budget:
                lines.append(line)
                used += 1 + len(line)
            else:
                avail = budget - used - 1
                if avail >= 24 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip(" ;,.-") + "…")
                break

        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip(" ;,.-") + "…"
        return text

    def list_items(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Список элементов проспективной памяти (`ProspectiveMemoryProto.list_items`)."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        if status is not None and str(status).strip():
            st = str(status).strip().lower()
            if st not in VALID_STATUSES:
                return []
            rows = self.store.all(
                "SELECT * FROM prospective_items WHERE instance_id=? AND status=? "
                "ORDER BY CASE WHEN next_due IS NULL THEN 1 ELSE 0 END, next_due ASC, id DESC LIMIT ?",
                int(iid), st, lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM prospective_items WHERE instance_id=? "
                "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, "
                "CASE WHEN next_due IS NULL THEN 1 ELSE 0 END, next_due ASC, id DESC LIMIT ?",
                int(iid), lim,
            )
        return [self._row_to_dict(r) for r in rows]

    def list_all(
        self,
        iid: int,
        include_inactive: bool = False,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Список элементов (по умолчанию только активные, при `include_inactive=True` — все)."""
        if include_inactive:
            return self.list_items(iid, status=None, limit=limit)
        return self.list_items(iid, status="active", limit=limit)

    def delete(self, iid: int, item_id: int) -> bool:
        """Удалить элемент проспективной памяти с проверкой `instance_id`."""
        cur = self.store.db.execute(
            "DELETE FROM prospective_items WHERE id=? AND instance_id=?",
            (int(item_id), int(iid)),
        )
        return cur.rowcount > 0
