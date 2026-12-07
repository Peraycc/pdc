"""StyleCalibrator: самокалибровка стиля общения Пур с версионированием и откатом.

Реализует:
- строго ограниченные параметры стиля (`DEFAULT_PARAMS`, `PARAM_BOUNDS`):
  `verbosity [-1.0, 1.0]`, `humor [0.0, 1.0]`, `analogy_depth [0.0, 1.0]`,
  `curiosity_rate [0.5, 1.5]`, `directness [0.0, 1.0]`;
- сбор реальных метрик из SQLite (`collect_metrics`): динамика `bond_log`,
  средняя длина и число сообщений собеседника, доля вовлечённых ответов
  (`reply_engagement_ratio`), число `prediction_errors` за 7 дней;
- еженедельную калибровку (`calibrate`, охранник `>= 7` дней при `force=False`):
  детерминированный плавный сдвиг (`±MAX_STEP_DELTA`) + опциональное уточнение
  через `smart`-LLM (`prompts.CALIBRATE_SYS`/`CALIBRATE`) с чистым откатом на
  детерминированный расчёт при `"{}"`, отказе или сбое модели;
- хранение версий в `style_calibration` с прозрачным русскоязычным `changelog`
  и чистым откатом `rollback(iid, version|to_version)` к любой предыдущей версии.
"""
from __future__ import annotations

import json
import logging
import math
import time
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..textutil import parse_json
from .contracts import is_agi_enabled

log = logging.getLogger("cognition.calibration")

WEEK_SEC = 7.0 * 86400.0
MAX_STEP_DELTA = 0.15

DEFAULT_PARAMS: dict[str, float] = {
    "verbosity": 0.0,
    "humor": 0.45,
    "analogy_depth": 0.5,
    "curiosity_rate": 1.0,
    "directness": 0.5,
}

PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    "verbosity": (-1.0, 1.0),
    "humor": (0.0, 1.0),
    "analogy_depth": (0.0, 1.0),
    "curiosity_rate": (0.5, 1.5),
    "directness": (0.0, 1.0),
}

_FALLBACK_CALIBRATE_SYS = (
    "[CALIBRATE_STYLE] Ты модуль мягкой самокалибровки стиля общения цифрового персонажа. "
    "Возвращай строго валидный JSON-объект по схеме без комментариев."
)

_FALLBACK_CALIBRATE = """[CALIBRATE_STYLE] Калибровка параметров стиля общения.
ТЕКУЩИЕ ПАРАМЕТРЫ: {current}
МЕТРИКИ: {metrics}
НЕДАВНИЕ ОШИБКИ ОЖИДАНИЙ: {recent_errors}
ИЗМЕНЕНИЕ ОТНОШЕНИЙ (bond_delta): {bond_delta}
Верни строго один JSON-объект:
{{"params": {{"verbosity": 0.0, "humor": 0.45, "analogy_depth": 0.5, "curiosity_rate": 1.0, "directness": 0.5}}, "changelog": "..."}}"""


def _safe_float(val: Any, default: float) -> float:
    try:
        if isinstance(val, bool) or val is None:
            return float(default)
        f = float(val)
        return f if math.isfinite(f) else float(default)
    except (TypeError, ValueError):
        return float(default)


def clamp_params(raw: dict[str, Any] | None, base: dict[str, float] | None = None) -> dict[str, float]:
    """Привести словарь параметров стиля к строгим границам `PARAM_BOUNDS`."""
    src = raw if isinstance(raw, dict) else {}
    fallback = base if isinstance(base, dict) else DEFAULT_PARAMS
    out: dict[str, float] = {}
    for key, (lo, hi) in PARAM_BOUNDS.items():
        fb = _safe_float(fallback.get(key), DEFAULT_PARAMS[key])
        val = _safe_float(src.get(key), fb) if key in src else fb
        out[key] = round(max(lo, min(hi, val)), 4)
    return out


def _bounded_step(cur: dict[str, float], target: dict[str, Any], max_delta: float = MAX_STEP_DELTA) -> dict[str, float]:
    """Плавный сдвиг от `cur` к `target` (не более `±max_delta` за шаг) с клампом в `PARAM_BOUNDS`."""
    out: dict[str, float] = {}
    step_lim = max(0.01, float(max_delta))
    for key, (lo, hi) in PARAM_BOUNDS.items():
        c = max(lo, min(hi, _safe_float(cur.get(key), DEFAULT_PARAMS[key])))
        if key in target and target[key] is not None and not isinstance(target[key], bool):
            t = _safe_float(target[key], c)
            delta = max(-step_lim, min(step_lim, t - c))
            nxt = c + delta
        else:
            nxt = c
        out[key] = round(max(lo, min(hi, nxt)), 4)
    return out


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _clean_text(text: Any, limit: int = 320) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


class StyleCalibrator:
    """Самокалибровка стиля общения с историей версий и мгновенным откатом."""

    def __init__(self, store: Any, clock: Any = None, event_bus: Any = None):
        self.store = store
        self.clock = clock
        self.event_bus = event_bus

    def _now(self, now: float | None = None) -> float:
        if now is not None:
            return float(now)
        if self.clock is not None:
            return float(self.clock.time())
        return float(time.time())

    def _has_table(self, name: str) -> bool:
        return bool(
            self.store.val(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                name,
            )
        )

    def _enrich_row(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "instance_id": int(row["instance_id"]),
            "version": int(row.get("version") or 1),
            "params": clamp_params(_parse_json_dict(row.get("params"))),
            "metrics": _parse_json_dict(row.get("metrics")),
            "changelog": str(row.get("changelog") or ""),
            "active": int(row.get("active") or 0),
            "created": float(row.get("created") or 0.0),
        }

    def current(self, iid: int) -> dict[str, Any]:
        """Вернуть активный снимок параметров стиля (или базовые значения по умолчанию)."""
        row = self.store.one(
            "SELECT * FROM style_calibration WHERE instance_id=? AND active=1 "
            "ORDER BY version DESC, id DESC LIMIT 1",
            iid,
        )
        if row is not None:
            return self._enrich_row(row)
        return {
            "id": 0,
            "instance_id": int(iid),
            "version": 0,
            "params": dict(DEFAULT_PARAMS),
            "metrics": {},
            "changelog": "",
            "active": 1,
            "created": 0.0,
        }

    def history(self, iid: int, limit: int = 10) -> list[dict[str, Any]]:
        """История версий калибровки инстанса от свежих к старым."""
        lim = max(0, int(limit))
        if lim == 0:
            return []
        rows = self.store.all(
            "SELECT * FROM style_calibration WHERE instance_id=? "
            "ORDER BY version DESC, id DESC LIMIT ?",
            iid, lim,
        )
        return [self._enrich_row(r) for r in rows]

    def collect_metrics(
        self,
        iid: int,
        since_ts: float,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Собрать метрики вовлечённости и качества диалогов инстанса из SQLite."""
        t = self._now(now)
        start = float(since_ts)
        if start > t:
            start = max(0.0, t - WEEK_SEC)

        # 1. Динамика отношений (bond_log).
        bond_delta = 0.0
        bond_events = 0
        if self._has_table("bond_log"):
            b_row = self.store.one(
                "SELECT COALESCE(SUM(delta), 0.0) AS s, COUNT(*) AS n "
                "FROM bond_log WHERE instance_id=? AND ts>=? AND ts<=?",
                iid, start, t,
            )
            if b_row is not None:
                bond_delta = round(_safe_float(b_row.get("s"), 0.0), 4)
                bond_events = int(b_row.get("n") or 0)

        # 2. Сообщения собеседника и Пур, средняя длина, доля вовлечённых ответов.
        user_lens: list[int] = []
        bot_lens: list[int] = []
        turns_by_conv: dict[int, list[str]] = {}
        if self._has_table("messages") and self._has_table("convs"):
            msg_rows = self.store.all(
                "SELECT m.conv_id, m.role, m.content "
                "FROM messages m JOIN convs c ON c.id = m.conv_id "
                "WHERE c.instance_id=? AND m.ts>=? AND m.ts<=? "
                "ORDER BY m.conv_id ASC, m.ts ASC, m.id ASC",
                iid, start, t,
            )
            for r in msg_rows:
                role = str(r.get("role") or "").strip().lower()
                text = str(r.get("content") or "").strip()
                cid = int(r["conv_id"])
                if role == "user":
                    user_lens.append(len(text))
                elif role == "assistant":
                    bot_lens.append(len(text))
                else:
                    continue
                seq = turns_by_conv.setdefault(cid, [])
                if not seq or seq[-1] != role:
                    seq.append(role)

        bot_turns = 0
        engaged_bot_turns = 0
        for seq in turns_by_conv.values():
            for idx, role in enumerate(seq):
                if role == "assistant":
                    bot_turns += 1
                    if idx + 1 < len(seq) and seq[idx + 1] == "user":
                        engaged_bot_turns += 1

        user_msg_count = len(user_lens)
        assistant_msg_count = len(bot_lens)
        user_avg_len = round(sum(user_lens) / user_msg_count, 2) if user_msg_count else 0.0
        assistant_avg_len = round(sum(bot_lens) / assistant_msg_count, 2) if assistant_msg_count else 0.0
        reply_engagement_ratio = (
            round(engaged_bot_turns / bot_turns, 4) if bot_turns > 0 else 0.0
        )

        # 3. Ошибки ожиданий (prediction_errors) за последние 7 дней.
        err_since = max(0.0, t - WEEK_SEC)
        pred_errors_7d = 0
        avg_surprise_7d = 0.0
        if self._has_table("prediction_errors"):
            pe_row = self.store.one(
                "SELECT COUNT(*) AS n, COALESCE(AVG(surprise), 0.0) AS avg_s "
                "FROM prediction_errors WHERE instance_id=? AND ts>=? AND ts<=?",
                iid, err_since, t,
            )
            if pe_row is not None:
                pred_errors_7d = int(pe_row.get("n") or 0)
                avg_surprise_7d = round(_safe_float(pe_row.get("avg_s"), 0.0), 4)

        return {
            "bond_delta": bond_delta,
            "bond_events": bond_events,
            "user_msg_count": user_msg_count,
            "assistant_msg_count": assistant_msg_count,
            "user_avg_len": user_avg_len,
            "assistant_avg_len": assistant_avg_len,
            "reply_engagement_ratio": reply_engagement_ratio,
            "pred_errors_7d": pred_errors_7d,
            "avg_surprise_7d": avg_surprise_7d,
            "window_since": round(start, 2),
            "window_until": round(t, 2),
        }

    def _deterministic_calibrate(
        self,
        cur_params: dict[str, float],
        metrics: dict[str, Any],
    ) -> tuple[dict[str, float], str]:
        """Детерминированная ограниченная коррекция стиля по собранным метрикам."""
        target = dict(cur_params)
        notes: list[str] = []

        u_cnt = int(metrics.get("user_msg_count") or 0)
        b_cnt = int(metrics.get("assistant_msg_count") or 0)
        u_avg = _safe_float(metrics.get("user_avg_len"), 0.0)
        engage = _safe_float(metrics.get("reply_engagement_ratio"), 0.0)
        bond_d = _safe_float(metrics.get("bond_delta"), 0.0)
        pe_7d = int(metrics.get("pred_errors_7d") or 0)

        # 1. Длина ответов (verbosity) подстраивается под длину реплик собеседника.
        if u_cnt >= 3:
            if u_avg < 35.0:
                target["verbosity"] = cur_params["verbosity"] - 0.10
                notes.append("собеседник пишет коротко — стала лаконичнее")
            elif u_avg > 140.0:
                target["verbosity"] = cur_params["verbosity"] + 0.10
                notes.append("собеседник пишет подробно — чуть увеличила развёрнутость")

        # 2. Юмор и ирония (humor): осторожнее при трениях/ошибках, свободнее при тёплом контакте.
        if bond_d <= -2.0 or pe_7d >= 4:
            target["humor"] = cur_params["humor"] - 0.08
            notes.append("снизила долю иронии на фоне трений и ошибок ожиданий")
        elif bond_d >= 3.0 and (b_cnt == 0 or engage >= 0.60):
            target["humor"] = cur_params["humor"] + 0.06
            notes.append("контакт тёплый — чуть добавила лёгкого юмора")

        # 3. Прямота (directness): мягче при минусе в отношениях, яснее при частых промахах ожиданий.
        if bond_d <= -2.0:
            target["directness"] = cur_params["directness"] - 0.07
            notes.append("сделала тон мягче")
        elif pe_7d >= 3:
            target["directness"] = cur_params["directness"] + 0.07
            notes.append("добавила ясности и прямоты, чтобы меньше расходиться в ожиданиях")

        # 4. Встречное любопытство (curiosity_rate): по вовлечённости на реплики.
        if b_cnt >= 3 and engage < 0.35:
            target["curiosity_rate"] = cur_params["curiosity_rate"] - 0.10
            notes.append("уменьшила частоту вопросов из-за низкой откликаемости")
        elif u_cnt >= 3 and engage >= 0.70:
            target["curiosity_rate"] = cur_params["curiosity_rate"] + 0.08
            notes.append("диалог живой — слегка усилила встречное любопытство")

        # 5. Глубина аналогий (analogy_depth).
        if u_cnt >= 3 and u_avg > 120.0 and pe_7d <= 2:
            target["analogy_depth"] = cur_params["analogy_depth"] + 0.06
            notes.append("чуть углубила образы и аналогии")
        elif u_cnt >= 3 and 0.0 < u_avg < 30.0:
            target["analogy_depth"] = cur_params["analogy_depth"] - 0.06
            notes.append("упростила образы под быстрый ритм переписки")

        new_params = _bounded_step(cur_params, target, MAX_STEP_DELTA)
        if notes:
            changelog = "Автокалибровка: " + "; ".join(notes) + "."
        else:
            changelog = "Автокалибровка: метрики ровные, параметры стиля сохранены без резких сдвигов."
        return new_params, changelog[:320]

    def _recent_error_lines(self, iid: int, since_ts: float, now: float) -> str:
        if not self._has_table("prediction_errors"):
            return "(нет)"
        rows = self.store.all(
            "SELECT domain, expected, actual, surprise FROM prediction_errors "
            "WHERE instance_id=? AND ts>=? AND ts<=? ORDER BY ts DESC, id DESC LIMIT 6",
            iid, since_ts, now,
        )
        if not rows:
            return "(нет)"
        return "\n".join(
            f"- [{r['domain']}] ждала: {str(r['expected'])[:60]} -> вышло: {str(r['actual'])[:60]} "
            f"(surprise={_safe_float(r.get('surprise'), 0.5):.2f})"
            for r in rows
        )

    def _resolve_event_bus(self, mind: Any) -> Any:
        if self.event_bus is not None:
            return self.event_bus
        cog = getattr(mind, "cognition", None) if mind is not None else None
        return getattr(cog, "event_bus", None) if cog is not None else None

    async def calibrate(
        self,
        iid: int,
        mind: Any = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Провести калибровку стиля (охранник >= 7 дней при force=False) и сохранить новую версию."""
        t = self._now(now)
        if not force:
            if not is_agi_enabled(self.store, "agi.calibration"):
                return None
            latest = self.store.one(
                "SELECT created FROM style_calibration WHERE instance_id=? "
                "ORDER BY created DESC, id DESC LIMIT 1",
                iid,
            )
            if latest is not None and (t - float(latest["created"] or 0.0)) < WEEK_SEC:
                return None

        cur_snap = self.current(iid)
        cur_params = dict(cur_snap["params"])
        since_ts = (
            float(cur_snap["created"])
            if cur_snap.get("created") and float(cur_snap["created"]) < t
            else max(0.0, t - WEEK_SEC)
        )
        metrics = self.collect_metrics(iid, since_ts, now=t)

        # 1. Базовая детерминированная калибровка (всегда гарантирует валидный результат).
        det_params, det_changelog = self._deterministic_calibrate(cur_params, metrics)
        final_params = dict(det_params)
        final_changelog = det_changelog

        # 2. Опциональное уточнение через smart-LLM с безопасным откатом к детерминизму.
        llm = getattr(mind, "llm", None) if mind is not None else None
        if llm is not None and callable(getattr(llm, "chat", None)):
            sys_prompt = getattr(prompts, "CALIBRATE_SYS", _FALLBACK_CALIBRATE_SYS)
            user_tpl = getattr(prompts, "CALIBRATE", _FALLBACK_CALIBRATE)
            recent_err_txt = self._recent_error_lines(iid, max(0.0, t - WEEK_SEC), t)
            user_prompt = user_tpl.format(
                current=json.dumps(cur_params, ensure_ascii=False),
                metrics=json.dumps(metrics, ensure_ascii=False),
                recent_errors=recent_err_txt,
                bond_delta=f"{metrics['bond_delta']:+.2f}",
            )
            try:
                raw = await llm.chat(
                    "smart",
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    max_tokens=360,
                    temperature=0.3,
                    json_mode=True,
                )
            except Exception as e:
                log.warning("самокалибровка #%s: сбой модели, откат на детерминизм: %s", iid, str(e)[:140])
                raw = ""

            data = parse_json(raw) if raw else None
            if isinstance(data, dict) and isinstance(data.get("params"), dict) and data["params"]:
                llm_raw_params = data["params"]
                has_numeric = any(
                    k in llm_raw_params
                    and llm_raw_params[k] is not None
                    and not isinstance(llm_raw_params[k], bool)
                    for k in PARAM_BOUNDS
                )
                if has_numeric:
                    final_params = _bounded_step(cur_params, llm_raw_params, MAX_STEP_DELTA)
                    cl = _clean_text(data.get("changelog") or "", 320)
                    if cl and not is_refusal(cl):
                        final_changelog = cl

        # 3. Атомарное сохранение новой активной версии в style_calibration.
        db = self.store.db
        with self.store._lock:
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                max_v = int(
                    self.store.val(
                        "SELECT COALESCE(MAX(version), 0) FROM style_calibration WHERE instance_id=?",
                        iid,
                    )
                    or 0
                )
                next_ver = max_v + 1
                db.execute(
                    "UPDATE style_calibration SET active=0 WHERE instance_id=? AND active=1",
                    (iid,),
                )
                cur = db.execute(
                    "INSERT INTO style_calibration("
                    "instance_id, version, params, metrics, changelog, active, created"
                    ") VALUES(?,?,?,?,?,1,?)",
                    (
                        iid,
                        next_ver,
                        json.dumps(final_params, ensure_ascii=False),
                        json.dumps(metrics, ensure_ascii=False),
                        final_changelog,
                        t,
                    ),
                )
                row_id = int(cur.lastrowid)
                if own_tx:
                    db.execute("COMMIT")
            except Exception:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise

        saved = self.store.one(
            "SELECT * FROM style_calibration WHERE id=? AND instance_id=?",
            row_id, iid,
        )
        result = self._enrich_row(saved) if saved is not None else {
            "id": row_id,
            "instance_id": int(iid),
            "version": next_ver,
            "params": final_params,
            "metrics": metrics,
            "changelog": final_changelog,
            "active": 1,
            "created": t,
        }

        bus = self._resolve_event_bus(mind)
        if bus is not None and callable(getattr(bus, "emit", None)):
            try:
                bus.emit(
                    iid,
                    "style_calibrated",
                    {"version": result["version"], "params": result["params"], "changelog": result["changelog"]},
                    source="calibration",
                    now=t,
                )
            except Exception:
                log.debug("не удалось отправить событие style_calibrated", exc_info=True)

        return result

    def rollback(
        self,
        iid: int,
        version: int | None = None,
        *,
        to_version: int | None = None,
    ) -> dict[str, Any] | None:
        """Откатить активную калибровку к предыдущей или указанной версии."""
        target_v = to_version if to_version is not None else version
        if target_v is not None:
            if isinstance(target_v, bool):
                return None
            target = self.store.one(
                "SELECT * FROM style_calibration WHERE instance_id=? AND version=? "
                "ORDER BY id DESC LIMIT 1",
                iid, int(target_v),
            )
        else:
            active_row = self.store.one(
                "SELECT id, version FROM style_calibration WHERE instance_id=? AND active=1 "
                "ORDER BY version DESC, id DESC LIMIT 1",
                iid,
            )
            if active_row is None:
                return None
            target = self.store.one(
                "SELECT * FROM style_calibration WHERE instance_id=? AND version<? "
                "ORDER BY version DESC, id DESC LIMIT 1",
                iid, int(active_row["version"]),
            )
            if target is None:
                target = self.store.one(
                    "SELECT * FROM style_calibration WHERE instance_id=? AND id<? "
                    "ORDER BY id DESC LIMIT 1",
                    iid, int(active_row["id"]),
                )

        if target is None:
            return None

        target_id = int(target["id"])
        db = self.store.db
        with self.store._lock:
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "UPDATE style_calibration SET active=0 WHERE instance_id=? AND active=1",
                    (iid,),
                )
                db.execute(
                    "UPDATE style_calibration SET active=1 WHERE id=? AND instance_id=?",
                    (target_id, iid),
                )
                if own_tx:
                    db.execute("COMMIT")
            except Exception:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise

        restored = self.store.one(
            "SELECT * FROM style_calibration WHERE id=? AND instance_id=?",
            target_id, iid,
        )
        return self._enrich_row(restored) if restored is not None else None

    def render_prompt(self, iid: int, max_chars: int = 240) -> str:
        """Компактная стилевая подсказка по активной калибровке для системного промпта."""
        budget = max(0, int(max_chars))
        if budget < 30:
            return ""
        snap = self.current(iid)
        if int(snap.get("version") or 0) <= 0:
            return ""
        p = snap["params"]

        hints: list[str] = []
        v = p["verbosity"]
        if v <= -0.25:
            hints.append("отвечай лаконично")
        elif v >= 0.25:
            hints.append("можно отвечать чуть развёрнутее")
        else:
            hints.append("средняя длина реплик")

        h = p["humor"]
        if h <= 0.25:
            hints.append("минимум иронии")
        elif h >= 0.65:
            hints.append("лёгкая ирония к месту")
        else:
            hints.append("умеренный юмор")

        a = p["analogy_depth"]
        if a <= 0.30:
            hints.append("простые прямые формулировки")
        elif a >= 0.70:
            hints.append("живые аналогии и образы")

        c = p["curiosity_rate"]
        if c <= 0.80:
            hints.append("не части с вопросами")
        elif c >= 1.20:
            hints.append("активное встречное любопытство")

        d = p["directness"]
        if d <= 0.35:
            hints.append("мягкий бережный тон")
        elif d >= 0.68:
            hints.append("ясно и прямо")

        text = f"КАЛИБРОВКА СТИЛЯ (v{snap['version']}): " + ", ".join(hints) + "."
        if len(text) > budget:
            text = text[: max(1, budget - 1)].rstrip(" ,;.") + "…"
        return text
