"""LLM-шлюз: роли моделей, цепочки запасных моделей, несколько провайдеров.

Роли:
  chat   — её реплики (быстрая; цель 2–5 с)
  smart  — рефлексия, факты, дневник, краски жизни (может быть медленнее)
  vision — картинки (M6)
  audio  — распознавание речи (M6)
  tts    — синтез речи (M7)
  embed  — векторные эмбеддинги для гибридной памяти (опционально)

Провайдеры — любые OpenAI-совместимые точки. Основной задают LLM_BASE_URL и LLM_API_KEY
(имя «main»), дополнительные — PROVIDER_<ИМЯ>_URL и PROVIDER_<ИМЯ>_KEY.
Цепочка моделей роли — MODEL_CHAT=модель1, модель2@имя_провайдера, …
Если первая не ответила за TIMEOUT_<РОЛЬ> секунд или упала, пробуется следующая.
Командой /model роль цепочка меняется без перезапуска (хранится в базе).
"""
import asyncio
import json
import logging
import math
import os
from dataclasses import dataclass

import httpx

from . import config

log = logging.getLogger("llm")
ROLES = ("chat", "smart", "vision", "audio", "tts", "embed")
DEFAULT_TIMEOUT = {"chat": 25, "smart": 90, "vision": 60, "audio": 120, "tts": 30, "embed": 20}
ATTEMPTS = 2  # попыток на одну модель, прежде чем перейти к следующей
RETRY_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, httpx.ConnectError,
                httpx.ConnectTimeout, httpx.PoolTimeout)
RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}


class BadReply(RuntimeError):
    """Сервис ответил, но не тем: пустое тело, HTML, обрыв."""


@dataclass
class Provider:
    name: str
    url: str
    key: str


def parse_completion(r):
    """(текст, usage, finish_reason, были ли размышления). Понимает и JSON, и поток «data: …»."""
    raw = r.text or ""
    ctype = r.headers.get("content-type", "")
    if "event-stream" in ctype or raw.lstrip().startswith("data:"):
        parts, usage, finish, reasoning = [], {}, None, False
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            try:
                ev = json.loads(line[5:])
            except ValueError:
                continue
            usage = ev.get("usage") or usage
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or ch.get("message") or {}
                if d.get("content"):
                    parts.append(d["content"])
                reasoning = reasoning or bool(d.get("reasoning_content") or d.get("reasoning"))
                finish = ch.get("finish_reason") or finish
        return "".join(parts).strip(), usage, finish, reasoning
    try:
        data = json.loads(raw)
    except ValueError:
        raise BadReply(f"не JSON (HTTP {r.status_code}, {ctype or 'без типа'}): {raw[:200]!r}") from None
    if not data.get("choices"):
        raise BadReply(f"в ответе нет choices: {raw[:200]!r}")
    ch = data["choices"][0]
    msg = ch.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    reasoning = bool(msg.get("reasoning_content") or msg.get("reasoning"))
    return (content or "").strip(), data.get("usage") or {}, ch.get("finish_reason"), reasoning


def load_providers():
    out = {"main": Provider("main", config.LLM_BASE_URL, config.LLM_API_KEY)}
    for k, v in os.environ.items():
        if k.startswith("PROVIDER_") and k.endswith("_URL") and v.strip():
            name = k[len("PROVIDER_"):-len("_URL")].lower()
            key = os.environ.get(f"PROVIDER_{name.upper()}_KEY", "")
            out[name] = Provider(name, v.strip().rstrip("/"), key.strip())
    return out


class Gateway:
    def __init__(self, store, clock, providers=None):
        self.store, self.clock = store, clock
        self.providers = providers or load_providers()
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=15))
        self.no_json_mode = set()   # (провайдер, модель), которые не понимают response_format — без него
        self.no_embed = set()       # (провайдер, модель), которые не поддерживают /embeddings
        self.no_embed_dim = set()   # (провайдер, модель), которые не принимают параметр dimensions

    # --- какие модели у роли ---
    def chain(self, role):
        """[(модель, провайдер), …] — сначала из настроек (/model), потом из .env."""
        raw = self.store.setting(f"model.{role}") or config.env(f"MODEL_{role.upper()}")
        if not raw:
            raw = {"chat": config.LLM_MODEL, "smart": config.LLM_MODEL,
                   "vision": config.LLM_MODEL, "audio": "whisper-1", "tts": "tts-1",
                   "embed": config.MODEL_EMBED}[role]
        if not raw:
            return []
        out = []
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            model, _, prov = item.rpartition("@") if "@" in item else (item, "", "main")
            prov = prov.lower() or "main"
            if prov not in self.providers:
                log.warning("провайдер %r для %s не задан в .env — беру main", prov, model)
                prov = "main"
            out.append((model, self.providers[prov]))
        return out

    def timeout(self, role):
        return config.env_float(f"TIMEOUT_{role.upper()}", DEFAULT_TIMEOUT[role])

    # --- запросы ---
    async def chat(self, role, messages, max_tokens=800, temperature=0.9, json_mode=False) -> str:
        """Текст ответа. Перебирает цепочку моделей роли; если не ответила ни одна — исключение.

        json_mode — попросить у провайдера ответ строго JSON-объектом (response_format: json_object).
        Кто этого не понимает (HTTP 400/422 про response_format), тому больше не предлагаем. Выключить: JSON_MODE=0."""
        errors = []
        json_mode = json_mode and config.env("JSON_MODE", "1") != "0"
        for model, prov in self.chain(role):
            try:
                return await asyncio.wait_for(
                    self._complete(role, model, prov, messages, max_tokens, temperature,
                                   json_mode and (prov.name, model) not in self.no_json_mode),
                    timeout=self.timeout(role))
            except asyncio.TimeoutError:
                self._stat(role, model, prov, False, err=f"таймаут {self.timeout(role):.0f} с")
                errors.append(f"{model}: таймаут")
                log.warning("%s (%s): таймаут %.0f с, следующая модель", model, role, self.timeout(role))
            except Exception as e:
                errors.append(f"{model}: {e}"[:200])
                log.warning("%s (%s): %s", model, role, f"{type(e).__name__}: {e}"[:300])
        raise RuntimeError("ни одна модель не ответила: " + "; ".join(errors))

    async def _complete(self, role, model, prov, messages, max_tokens, temperature, json_mode=False):
        t0 = self.clock.time()
        text = ""
        try:
            for attempt in range(1, ATTEMPTS + 2):
                body = {"model": model, "messages": messages, "stream": False,
                        "temperature": temperature, "max_tokens": max_tokens}
                if json_mode:
                    body["response_format"] = {"type": "json_object"}
                r = await self._post(f"{prov.url}/chat/completions", prov, json=body)
                if json_mode and r.status_code in (400, 422) and any(w in (r.text or "").lower() for w in ("response_format", "json")):
                    self.no_json_mode.add((prov.name, model))
                    log.info("%s: не понимает response_format — дальше без JSON-режима", model)
                    json_mode = False
                    body.pop("response_format", None)
                    r = await self._post(f"{prov.url}/chat/completions", prov, json=body)
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                try:
                    text, usage, finish, reasoning = parse_completion(r)
                except BadReply:
                    if attempt > ATTEMPTS:
                        raise
                    await asyncio.sleep(1.5 * attempt)
                    continue
                if text:
                    break
                # «думающая» модель потратила лимит на размышления — даём больше места
                log.warning("%s: пустой ответ (finish=%s%s), повтор с большим лимитом",
                            model, finish, ", были размышления" if reasoning else "")
                if attempt > ATTEMPTS:
                    raise BadReply(f"пустой ответ (finish_reason={finish})")
                max_tokens = min(max_tokens * 3, 8000)
        except Exception as e:
            self._stat(role, model, prov, False, err=str(e)[:200])
            raise
        self._stat(role, model, prov, True, self.clock.time() - t0, usage.get("prompt_tokens", 0),
                   usage.get("completion_tokens") or max(1, len(text) // 3))
        return text

    async def _post(self, url, prov, **kw):
        headers = dict(kw.pop("headers", None) or {})
        key = (prov.key or "").strip()
        if key:
            headers.setdefault("Authorization", f"Bearer {key}")
        for attempt in range(1, ATTEMPTS + 2):
            last = attempt > ATTEMPTS
            try:
                r = await self.client.post(url, headers=headers, **kw)
            except RETRY_ERRORS as e:
                if last:
                    raise
                log.warning("%s: %s, повтор %d", prov.name, type(e).__name__, attempt)
                await asyncio.sleep(1.5 * attempt ** 2)
                continue
            if r.status_code in RETRY_STATUS and not last:
                ra = r.headers.get("retry-after", "")
                delay = float(ra) if ra.replace(".", "", 1).isdigit() else 2 * attempt ** 2
                await asyncio.sleep(min(delay, 10))
                continue
            return r

    async def transcribe(self, data: bytes, filename: str, mime: str, language="") -> str:
        errors = []
        for model, prov in self.chain("audio"):
            form = {"model": model, "response_format": "json"}
            if language:
                form["language"] = language
            t0 = self.clock.time()
            try:
                r = await asyncio.wait_for(
                    self._post(f"{prov.url}/audio/transcriptions", prov, data=form,
                               files={"file": (filename, data, mime)}, timeout=180),
                    timeout=self.timeout("audio"),
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                self._stat("audio", model, prov, True, self.clock.time() - t0)
                try:
                    return (r.json().get("text") or "").strip()
                except ValueError:
                    return r.text.strip()
            except asyncio.TimeoutError:
                err = f"таймаут {self.timeout('audio'):.0f} с"
                self._stat("audio", model, prov, False, err=err)
                errors.append(f"{model}: {err}")
                log.warning("%s (audio): %s", model, err)
            except Exception as e:
                err = str(e)[:200]
                self._stat("audio", model, prov, False, self.clock.time() - t0, err=err)
                errors.append(f"{model}: {err}")
                log.warning("%s (audio): %s", model, err)
        raise RuntimeError("ни одна модель audio не ответила: " + "; ".join(errors))

    async def speak(self, text: str, voice: str = "alloy") -> bytes:
        """Синтез речи (TTS). Возвращает mp3. Использует OpenAI-совместимый TTS API."""
        errors = []
        for model, prov in self.chain("tts"):
            t0 = self.clock.time()
            try:
                r = await asyncio.wait_for(
                    self._post(f"{prov.url}/audio/speech", prov,
                               json={"model": model, "input": text, "voice": voice, "response_format": "mp3"},
                               timeout=60),
                    timeout=self.timeout("tts"),
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                self._stat("tts", model, prov, True, self.clock.time() - t0)
                log.info("синтезировала речь: %d символов → %d байт", len(text), len(r.content))
                return r.content
            except asyncio.TimeoutError:
                err = f"таймаут {self.timeout('tts'):.0f} с"
                self._stat("tts", model, prov, False, err=err)
                errors.append(f"{model}: {err}")
                log.warning("%s (tts): %s", model, err)
            except Exception as e:
                err = str(e)[:200]
                self._stat("tts", model, prov, False, self.clock.time() - t0, err=err)
                errors.append(f"{model}: {err}")
                log.warning("%s (tts): %s", model, err)
        raise RuntimeError("TTS синтез не удался: " + "; ".join(errors))

    async def embed(self, texts: list[str], role: str = "embed") -> tuple[str, list[list[float]]] | None:
        """Получить эмбеддинги через OpenAI-совместимый POST /embeddings.

        Возвращает (model_id, vectors) в порядке исходных texts или None, если роль не настроена/недоступна.
        """
        if not texts:
            return None
        chain = self.chain(role)
        if not chain:
            return None
        dim = config.EMBED_DIM or config.env_int("EMBED_DIM", 0)
        payload_texts = list(texts)
        for model, prov in chain:
            if (prov.name, model) in self.no_embed:
                continue
            body = {"model": model, "input": payload_texts}
            use_dim = dim > 0 and (prov.name, model) not in self.no_embed_dim
            if use_dim:
                body["dimensions"] = dim
            t0 = self.clock.time()
            try:
                r = await asyncio.wait_for(
                    self._post(f"{prov.url}/embeddings", prov, json=body),
                    timeout=self.timeout(role),
                )
                if use_dim and r.status_code in (400, 422):
                    self.no_embed_dim.add((prov.name, model))
                    log.info("%s: не поддерживает dimensions=%d — повторяю без него", model, dim)
                    body.pop("dimensions", None)
                    r = await asyncio.wait_for(
                        self._post(f"{prov.url}/embeddings", prov, json=body),
                        timeout=self.timeout(role),
                    )
                if r.status_code in (400, 404, 422):
                    self.no_embed.add((prov.name, model))
                    err = f"HTTP {r.status_code}: {(r.text or '')[:200]}"
                    self._stat(role, model, prov, False, self.clock.time() - t0, err=err)
                    log.warning("%s (%s): не поддерживает /embeddings (%s) — отключена", model, role, err)
                    continue
                if r.status_code >= 400:
                    err = f"HTTP {r.status_code}: {(r.text or '')[:200]}"
                    self._stat(role, model, prov, False, self.clock.time() - t0, err=err)
                    log.warning("%s (%s): %s", model, role, err)
                    continue
                try:
                    data = r.json()
                except ValueError:
                    raise BadReply(f"не JSON от /embeddings (HTTP {r.status_code})") from None
                if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                    raise BadReply("в ответе /embeddings нет списка data")
                raw_items = data["data"]
                if len(raw_items) != len(payload_texts):
                    raise BadReply(f"в ответе /embeddings {len(raw_items)} векторов вместо {len(payload_texts)}")
                indexed = []
                for pos, item in enumerate(raw_items):
                    if not isinstance(item, dict):
                        raise BadReply("элемент data в /embeddings не объект")
                    vec = item.get("embedding")
                    if not isinstance(vec, list) or not vec:
                        raise BadReply("пустой вектор в /embeddings")
                    try:
                        floats = [float(x) for x in vec]
                    except (TypeError, ValueError):
                        raise BadReply("нечисловой вектор в /embeddings") from None
                    if not all(math.isfinite(x) for x in floats):
                        raise BadReply("NaN/Inf в векторе /embeddings")
                    idx = item.get("index", pos)
                    if not isinstance(idx, int) or isinstance(idx, bool):
                        idx = pos
                    indexed.append((idx, pos, floats))
                indexed.sort(key=lambda item: (item[0], item[1]))
                vectors = [item[2] for item in indexed]
                if len({len(v) for v in vectors}) != 1:
                    raise BadReply("разная размерность векторов в ответе /embeddings")
                usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                ptok = usage.get("prompt_tokens") or usage.get("total_tokens") or 0
                self._stat(role, model, prov, True, self.clock.time() - t0, ptok, 0)
                model_id = f"{model}@{prov.name}" if prov.name != "main" else model
                return model_id, vectors
            except asyncio.TimeoutError:
                err = f"таймаут {self.timeout(role):.0f} с"
                self._stat(role, model, prov, False, err=err)
                log.warning("%s (%s): %s", model, role, err)
            except Exception as e:
                err = str(e)[:200]
                self._stat(role, model, prov, False, self.clock.time() - t0, err=err)
                log.warning("%s (%s): %s", model, role, err)
        return None

    async def list_models(self, provider="main"):
        prov = self.providers.get(provider) or self.providers["main"]
        key = (prov.key or "").strip()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = await self.client.get(f"{prov.url}/models", headers=headers, timeout=20)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        payload = r.json()
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = payload.get("data") or payload.get("models") or []
        else:
            items = []
        ids = []
        for item in items:
            if isinstance(item, str):
                mid = item.strip()
            elif isinstance(item, dict):
                mid = str(item.get("id") or item.get("name") or "").strip()
            else:
                mid = ""
            if mid:
                ids.append(mid)
        return sorted(set(ids))

    # --- статистика ---
    def _stat(self, role, model, prov, ok, latency=None, ptok=0, ctok=0, err=None):
        try:
            self.store.run("INSERT INTO llm_calls(ts, role, model, provider, ok, latency, ptok, ctok, err) "
                           "VALUES(?,?,?,?,?,?,?,?,?)", self.clock.time(), role, model, prov.name,
                           int(ok), latency, ptok, ctok, err)
        except Exception:
            log.exception("статистика моделей не записалась")

    def stats(self, since_ts=0):
        return self.store.all(
            "SELECT role, model, COUNT(*) calls, SUM(ok) ok, AVG(CASE WHEN ok THEN latency END) lat, "
            "AVG(CASE WHEN ok THEN ptok END) ptok, AVG(CASE WHEN ok THEN ctok END) ctok "
            "FROM llm_calls WHERE ts>=? GROUP BY role, model ORDER BY role, calls DESC", since_ts)

    async def close(self):
        await self.client.aclose()
