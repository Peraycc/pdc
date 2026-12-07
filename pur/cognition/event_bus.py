"""CognitiveEventBus: реактивная шина когнитивных событий Пур.

Обеспечивает слабую связанность между слоями когнитивной архитектуры:
- подписка на конкретные типы событий (`KNOWN_EVENT_TYPES` и любые пользовательские)
  и на wildcard `"*"` с защитой от дублирования по `(event_type, handler_name)`;
- синхронная публикация `emit(...)` с соблюдением тумблера `agi.event_bus`,
  жёсткой защитой от бесконечных циклов и рекурсии (`MAX_CHAIN_DEPTH = 3`,
  отслеживается как явный `_depth`, так и фактическая глубина вложенных `emit`),
  изоляцией ошибок каждого обработчика (`try/except`) и фиксацией `handled_by`;
- персистентный журнал `cognition_events` в SQLite с автоматической обрезкой
  до последних 500 записей на каждый `instance_id` и сводкой `stats(iid)`.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from .contracts import is_agi_enabled

log = logging.getLogger("cognition.event_bus")

MAX_CHAIN_DEPTH = 3
MAX_EVENTS_PER_INSTANCE = 500

KNOWN_EVENT_TYPES: tuple[str, ...] = (
    "concept_corrected",
    "concept_learned",
    "belief_revised",
    "hypothesis_refuted",
    "hypothesis_confirmed",
    "affect_spike",
    "creative_done",
    "interest_peak",
    "research_done",
    "doc_ingested",
    "calibration_updated",
)


def _clean_str(val: Any, limit: int = 80) -> str:
    return " ".join(str(val or "").split()).strip()[:limit]


def _json_safe(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        return "{}"


def _parse_json_obj(raw: Any, expected_type: type) -> Any:
    if isinstance(raw, expected_type):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, expected_type):
                return parsed
        except ValueError:
            pass
    return expected_type()


def _detect_arity(fn: Callable[..., Any]) -> int:
    """Определить число позиционных аргументов обработчика (1=event, 2=(iid,payload), 3=(iid,type,payload))."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return 1
    pos_params = [
        p for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if has_varargs and len(pos_params) == 0:
        return 1
    if len(pos_params) == 0:
        return 0
    if len(pos_params) == 1:
        return 1
    if len(pos_params) == 2:
        # Если 2-й аргумент имеет значение по умолчанию, а 1-й — event, передаём 1 аргумент,
        # если только имена не указывают явно на (iid, payload).
        p0 = pos_params[0].name.lower()
        p1 = pos_params[1]
        if p1.default is inspect.Parameter.empty or p0 in ("iid", "instance_id"):
            return 2
        return 1
    if len(pos_params) >= 3:
        p0 = pos_params[0].name.lower()
        if pos_params[2].default is inspect.Parameter.empty or p0 in ("iid", "instance_id"):
            return 3
        if pos_params[1].default is inspect.Parameter.empty:
            return 2
        return 1
    return 1


class CognitiveEventBus:
    """Реактивная шина когнитивных событий с журналом в `cognition_events` и защитой от циклов."""

    def __init__(
        self,
        store: Any,
        clock: Any,
        max_depth: int = MAX_CHAIN_DEPTH,
        max_events: int = MAX_EVENTS_PER_INSTANCE,
    ):
        self.store = store
        self.clock = clock
        self.max_depth = max(0, int(max_depth))
        self.max_events = max(1, int(max_events))
        # event_type -> list[(handler_name, fn, arity)]
        self._subs: dict[str, list[tuple[str, Callable[..., Any], int]]] = {}
        self._lock = threading.RLock()
        self._tls = threading.local()

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _current_depth(self) -> int:
        return int(getattr(self._tls, "depth", 0))

    def subscribe(
        self,
        event_type: str,
        handler: Any = None,
        name: Any = "",
        *,
        handler_name: str | None = None,
        fn: Any = None,
    ) -> str:
        """Подписать обработчик на конкретный `event_type` или wildcard `"*"`.

        Поддерживает оба порядка аргументов:
        - `EventBusProto`: `subscribe(event_type, handler, name="")`
        - краткий/именованный: `subscribe(event_type, handler_name, fn)`
        """
        et = _clean_str(event_type, 80)
        if not et:
            raise ValueError("event_type must be non-empty")

        callback: Any = fn
        resolved_name: str = handler_name or ""

        if callback is None:
            if callable(handler):
                callback = handler
                if isinstance(name, str) and name.strip() and not resolved_name:
                    resolved_name = name.strip()
            elif callable(name):
                callback = name
                if isinstance(handler, str) and handler.strip() and not resolved_name:
                    resolved_name = handler.strip()
        else:
            if not resolved_name:
                if isinstance(handler, str) and handler.strip():
                    resolved_name = handler.strip()
                elif isinstance(name, str) and name.strip():
                    resolved_name = name.strip()

        if not callable(callback):
            raise TypeError("subscribe requires a callable handler")

        hname = _clean_str(resolved_name or getattr(callback, "__name__", "") or "handler", 80) or "handler"
        arity = _detect_arity(callback)

        with self._lock:
            bucket = self._subs.setdefault(et, [])
            for idx, (existing_name, _, _) in enumerate(bucket):
                if existing_name == hname:
                    bucket[idx] = (hname, callback, arity)
                    return hname
            bucket.append((hname, callback, arity))
        return hname

    def unsubscribe(self, event_type: str, handler_name: str) -> bool:
        """Отписать обработчик по типу события и имени."""
        et = _clean_str(event_type, 80)
        hname = _clean_str(handler_name, 80)
        with self._lock:
            bucket = self._subs.get(et)
            if not bucket:
                return False
            new_bucket = [entry for entry in bucket if entry[0] != hname]
            if len(new_bucket) == len(bucket):
                return False
            if new_bucket:
                self._subs[et] = new_bucket
            else:
                self._subs.pop(et, None)
            return True

    def _matching_handlers(self, event_type: str) -> list[tuple[str, Callable[..., Any], int]]:
        with self._lock:
            exact = list(self._subs.get(event_type, ()))
            wild = list(self._subs.get("*", ())) if event_type != "*" else []
        out: list[tuple[str, Callable[..., Any], int]] = []
        seen: set[tuple[str, int]] = set()
        for entry in exact + wild:
            key = (entry[0], id(entry[1]))
            if key not in seen:
                seen.add(key)
                out.append(entry)
        return out

    def _invoke_handler(
        self,
        hname: str,
        fn: Callable[..., Any],
        arity: int,
        event: dict[str, Any],
    ) -> bool:
        try:
            if arity == 0:
                res = fn()
            elif arity == 2:
                res = fn(event["instance_id"], event["payload"])
            elif arity == 3:
                res = fn(event["instance_id"], event["event_type"], event["payload"])
            else:
                res = fn(event)
        except Exception as e:
            log.warning(
                "обработчик события %s (%s) для #%s упал: %s",
                event["event_type"], hname, event["instance_id"], str(e)[:160],
            )
            return False

        # Если обработчик оказался корутиной — аккуратно запланировать или закрыть без утечки.
        if inspect.iscoroutine(res):
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(res)
                return True
            except RuntimeError:
                res.close()
                log.warning(
                    "асинхронный обработчик %s для события %s пропущен вне event loop",
                    hname, event["event_type"],
                )
                return False

        return res is not False

    def _prune(self, iid: int) -> None:
        if self.store is None:
            return
        cnt = int(
            self.store.val("SELECT COUNT(*) FROM cognition_events WHERE instance_id=?", iid) or 0
        )
        if cnt <= self.max_events:
            return
        self.store.db.execute(
            "DELETE FROM cognition_events WHERE instance_id=? AND id NOT IN ("
            "SELECT id FROM cognition_events WHERE instance_id=? ORDER BY ts DESC, id DESC LIMIT ?"
            ")",
            (iid, iid, self.max_events),
        )

    def emit(
        self,
        iid: int,
        event_type: str,
        payload: dict[str, Any] | str | None = None,
        source: str | dict[str, Any] | None = "",
        now: float | None = None,
        _depth: int | None = None,
    ) -> dict[str, Any]:
        """Опубликовать событие, вызвать подписчиков и записать событие в `cognition_events`.

        Поддерживает оба порядка аргументов:
        - `EventBusProto`: `emit(iid, event_type, payload=..., source=..., now=...)`
        - краткий порядок: `emit(iid, event_type, source, payload=..., now=..., _depth=...)`
        """
        et = _clean_str(event_type, 80)
        t = self._now(now)

        # Нормализация порядка аргументов (dict payload vs str source).
        eff_payload: dict[str, Any]
        eff_source: str
        if isinstance(payload, str):
            eff_source = _clean_str(payload, 80)
            eff_payload = dict(source) if isinstance(source, dict) else {}
        elif isinstance(source, dict):
            eff_payload = dict(source)
            eff_source = _clean_str(payload, 80) if isinstance(payload, str) else ""
        else:
            eff_payload = dict(payload) if isinstance(payload, dict) else {}
            eff_source = _clean_str(source, 80)

        if not et:
            return {
                "id": 0,
                "instance_id": int(iid),
                "event_type": "",
                "source": eff_source,
                "payload": eff_payload,
                "handled_by": [],
                "ts": t,
                "depth": 0,
                "dropped": True,
                "reason": "empty_event_type",
            }

        if self.store is not None and not is_agi_enabled(self.store, "agi.event_bus"):
            return {
                "id": 0,
                "instance_id": int(iid),
                "event_type": et,
                "source": eff_source,
                "payload": eff_payload,
                "handled_by": [],
                "ts": t,
                "depth": 0,
                "dropped": True,
                "disabled": True,
                "reason": "disabled",
            }

        cur_depth = self._current_depth()
        explicit_depth = max(0, int(_depth)) if _depth is not None else 0
        eff_depth = max(cur_depth, explicit_depth)
        if eff_depth > self.max_depth:
            log.warning(
                "событие %s (#%s) остановлено защитой от циклов (depth=%d > %d)",
                et, iid, eff_depth, self.max_depth,
            )
            return {
                "id": 0,
                "instance_id": int(iid),
                "event_type": et,
                "source": eff_source,
                "payload": eff_payload,
                "handled_by": [],
                "ts": t,
                "depth": eff_depth,
                "dropped": True,
                "reason": "max_depth",
            }

        eid = 0
        payload_json = _json_safe(eff_payload)
        if self.store is not None:
            eid = int(
                self.store.run(
                    "INSERT INTO cognition_events("
                    "instance_id, event_type, source, payload, handled_by, ts"
                    ") VALUES(?,?,?,?,?,?)",
                    int(iid), et, eff_source, payload_json, "[]", t,
                )
            )

        event_ctx: dict[str, Any] = {
            "id": eid,
            "iid": int(iid),
            "instance_id": int(iid),
            "event_type": et,
            "source": eff_source,
            "payload": eff_payload,
            "ts": t,
            "depth": eff_depth,
        }

        handled_by: list[str] = []
        handlers = self._matching_handlers(et)
        prev_depth = cur_depth
        self._tls.depth = eff_depth + 1
        try:
            for hname, fn, arity in handlers:
                if self._invoke_handler(hname, fn, arity, event_ctx):
                    handled_by.append(hname)
        finally:
            self._tls.depth = prev_depth

        if self.store is not None and eid:
            self.store.run(
                "UPDATE cognition_events SET handled_by=? WHERE id=? AND instance_id=?",
                _json_safe(handled_by), eid, int(iid),
            )
            self._prune(int(iid))

        return {
            "id": eid,
            "instance_id": int(iid),
            "event_type": et,
            "source": eff_source,
            "payload": eff_payload,
            "handled_by": handled_by,
            "ts": t,
            "depth": eff_depth,
            "dropped": False,
        }

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "instance_id": int(row["instance_id"]),
            "event_type": str(row.get("event_type") or ""),
            "source": str(row.get("source") or ""),
            "payload": _parse_json_obj(row.get("payload"), dict),
            "handled_by": _parse_json_obj(row.get("handled_by"), list),
            "ts": float(row.get("ts") or 0.0),
        }

    def recent(
        self,
        iid: int,
        event_type: str | int | None = None,
        limit: int | str | None = 25,
    ) -> list[dict[str, Any]]:
        """Вернуть последние события инстанса (от новых к старым).

        Поддерживает оба порядка аргументов:
        - `EventBusProto`: `recent(iid, event_type=None, limit=20)`
        - краткий порядок: `recent(iid, limit=25, event_type=None)`
        """
        eff_type: str | None = None
        eff_limit = 25
        if isinstance(event_type, int) and not isinstance(event_type, bool):
            eff_limit = event_type
            if isinstance(limit, str) and limit.strip():
                eff_type = _clean_str(limit, 80)
        else:
            if isinstance(event_type, str) and event_type.strip():
                eff_type = _clean_str(event_type, 80)
            if isinstance(limit, int) and not isinstance(limit, bool):
                eff_limit = limit
            elif isinstance(limit, str) and limit.strip() and eff_type is None:
                eff_type = _clean_str(limit, 80)

        lim = max(0, int(eff_limit))
        if lim == 0 or self.store is None:
            return []

        if eff_type:
            rows = self.store.all(
                "SELECT * FROM cognition_events WHERE instance_id=? AND event_type=? "
                "ORDER BY ts DESC, id DESC LIMIT ?",
                int(iid), eff_type, lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM cognition_events WHERE instance_id=? "
                "ORDER BY ts DESC, id DESC LIMIT ?",
                int(iid), lim,
            )
        return [self._row_to_dict(r) for r in rows]

    def stats(self, iid: int) -> dict[str, Any]:
        """Сводка по журналу событий инстанса и активным подписчикам."""
        total = 0
        by_type: dict[str, int] = {}
        by_source: dict[str, int] = {}
        last_ts: float | None = None

        if self.store is not None:
            total = int(
                self.store.val("SELECT COUNT(*) FROM cognition_events WHERE instance_id=?", int(iid)) or 0
            )
            for r in self.store.all(
                "SELECT event_type, COUNT(*) AS cnt FROM cognition_events "
                "WHERE instance_id=? GROUP BY event_type ORDER BY cnt DESC, event_type ASC",
                int(iid),
            ):
                by_type[str(r["event_type"])] = int(r["cnt"])
            for r in self.store.all(
                "SELECT source, COUNT(*) AS cnt FROM cognition_events "
                "WHERE instance_id=? GROUP BY source ORDER BY cnt DESC, source ASC",
                int(iid),
            ):
                by_source[str(r["source"] or "")] = int(r["cnt"])
            raw_last = self.store.val(
                "SELECT MAX(ts) FROM cognition_events WHERE instance_id=?",
                int(iid),
            )
            last_ts = float(raw_last) if raw_last is not None else None

        with self._lock:
            subs_map = {et: [entry[0] for entry in entries] for et, entries in self._subs.items()}
            subs_count = sum(len(v) for v in subs_map.values())

        return {
            "instance_id": int(iid),
            "total": total,
            "by_type": by_type,
            "by_source": by_source,
            "subscribers": subs_map,
            "subscribers_count": subs_count,
            "last_ts": last_ts,
        }
