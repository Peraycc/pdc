"""Офлайн-тесты Desktop Vision (pur/desktop.py): приватность, блок-лист, PNG, дедуп, auto_tick.

    python tests/test_desktop.py
"""
import asyncio
import base64
import json
import os
import struct
import sys
import zlib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Явно гарантируем чистый старт env без DESKTOP_VISION перед импортом
os.environ.pop("DESKTOP_VISION", None)
os.environ.pop("DESKTOP_BLOCKLIST", None)
os.environ.pop("DESKTOP_AUTO_SEC", None)
os.environ.pop("DESKTOP_WINDOW_ONLY", None)

from pur.clock import FakeClock  # noqa: E402
from pur.cognition.workspace import GlobalWorkspace  # noqa: E402
from pur.desktop import (  # noqa: E402
    DEFAULT_BLOCKLIST,
    DISABLED_REASON,
    PNG_SIGNATURE,
    DesktopVision,
    capture_screen_png,
    downscale_rgb,
    encode_rgb_png,
    get_active_window,
)
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


class FakeVisionLLM:
    def __init__(self, reply="В VS Code открыт Python-файл desktop.py с кодом тестов."):
        self.reply = reply
        self.calls: list[tuple[str, list, dict]] = []
        self.fail: bool = False
        self.has_vision: bool = True

    def chain(self, role):
        if role == "vision" and not self.has_vision:
            return []

        class _Prov:
            name = "fake"

        return [("fake-vision", _Prov())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages, kw))
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("vision backend error")
        return self.reply


def _make_rgb(w: int, h: int, seed: int = 0) -> bytes:
    buf = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            i = (y * w + x) * 3
            buf[i] = (x * 7 + seed) % 256
            buf[i + 1] = (y * 11 + seed * 3) % 256
            buf[i + 2] = (x + y + seed * 5) % 256
    return bytes(buf)


def _parse_png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data.startswith(PNG_SIGNATURE), "missing PNG signature"
    pos = len(PNG_SIGNATURE)
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(data):
        length = struct.unpack("!I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        crc_actual = struct.unpack("!I", data[pos + 8 + length : pos + 12 + length])[0]
        crc_expected = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        assert crc_actual == crc_expected, f"CRC mismatch for {ctype!r}"
        chunks.append((ctype, payload))
        pos += 12 + length
    assert pos == len(data), "trailing bytes after PNG chunks"
    return chunks


def _create_instance(store: Store, ts: float) -> int:
    uid = store.run("INSERT INTO users(name, is_owner, created) VALUES(?,?,?)", "Owner", 1, ts)
    return store.run("INSERT INTO instances(owner_id, state, created) VALUES(?,?,?)", uid, "{}", ts)


async def main():
    ok: list[bool] = []

    def check(cond: bool, label: str):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + label)

    # =========================================================================
    # 1. Pure-Python PNG encoder & nearest-neighbor RGB downscaler
    # =========================================================================
    rgb_small = _make_rgb(4, 3, seed=1)
    png_small = encode_rgb_png(4, 3, rgb_small)
    chunks = _parse_png_chunks(png_small)
    ctypes_list = [c[0] for c in chunks]
    check(png_small.startswith(b"\x89PNG\r\n\x1a\n"), "encode_rgb_png: валидная PNG-сигнатура \\x89PNG")
    check(ctypes_list == [b"IHDR", b"IDAT", b"IEND"], f"encode_rgb_png: чанки IHDR/IDAT/IEND ({ctypes_list})")

    ihdr_w, ihdr_h, depth, color_type, comp, filt, interlace = struct.unpack("!IIBBBBB", chunks[0][1])
    check((ihdr_w, ihdr_h, depth, color_type, comp, filt, interlace) == (4, 3, 8, 2, 0, 0, 0),
          "encode_rgb_png: корректные поля IHDR (4x3, 8-bit RGB)")

    raw_scanlines = zlib.decompress(chunks[1][1])
    stride = 4 * 3
    recovered = bytearray()
    filter_ok = True
    for y in range(3):
        off = y * (stride + 1)
        if raw_scanlines[off] != 0:
            filter_ok = False
        recovered.extend(raw_scanlines[off + 1 : off + 1 + stride])
    check(filter_ok and bytes(recovered) == rgb_small, "encode_rgb_png: IDAT распаковывается ровно в исходный RGB")

    # downscale_rgb: уменьшение и сохранение размеров <= max_width
    w_same, h_same, rgb_same = downscale_rgb(4, 3, rgb_small, max_width=1280)
    check((w_same, h_same) == (4, 3) and rgb_same == rgb_small, "downscale_rgb: не трогает кадр <= max_width")

    big_rgb = bytes(1920 * 1080 * 3)
    dw, dh, scaled = downscale_rgb(1920, 1080, big_rgb, max_width=1280)
    check((dw, dh) == (1280, 720) and len(scaled) == 1280 * 720 * 3,
          f"downscale_rgb: 1920x1080 -> {dw}x{dh} (ожидалось 1280x720)")

    dw2, dh2, scaled2 = downscale_rgb(200, 100, _make_rgb(200, 100, seed=7), max_width=50)
    check((dw2, dh2) == (50, 25) and len(scaled2) == 50 * 25 * 3,
          f"downscale_rgb: 200x100 -> {dw2}x{dh2} (50x25)")
    png_scaled = encode_rgb_png(dw2, dh2, scaled2)
    check(png_scaled.startswith(PNG_SIGNATURE), "encode_rgb_png работает после downscale_rgb")

    bad_png_err = False
    try:
        encode_rgb_png(4, 4, b"\x00" * 10)
    except ValueError:
        bad_png_err = True
    check(bad_png_err, "encode_rgb_png: ValueError на неверной длине RGB-буфера")

    # =========================================================================
    # 2. Default OFF privacy guarantee
    # =========================================================================
    clock = FakeClock(datetime(2026, 12, 7, 15, 0, tzinfo=TZ))
    store = Store(":memory:")
    iid = _create_instance(store, clock.time())
    workspace = GlobalWorkspace(store, clock)
    llm = FakeVisionLLM()

    capture_calls: list[dict] = []
    window_calls = [0]
    current_win = {"title": "Visual Studio Code — desktop.py", "process": "Code.exe", "pid": 4242, "supported": True}
    frame_a = encode_rgb_png(8, 6, _make_rgb(8, 6, seed=10))
    frame_b = encode_rgb_png(8, 6, _make_rgb(8, 6, seed=99))
    active_frame = [frame_a]

    def fake_window():
        window_calls[0] += 1
        return dict(current_win)

    def fake_capture(max_width=1280, window_only=False):
        capture_calls.append({"max_width": max_width, "window_only": window_only})
        return active_frame[0]

    dv = DesktopVision(store, clock, llm=llm, capture_fn=fake_capture, window_fn=fake_window, workspace=workspace)

    check(dv.is_enabled() is False, "privacy: по умолчанию Desktop Vision ВЫКЛЮЧЕН")
    res_off = await dv.inspect(iid, question="что на экране?")
    check(res_off.get("ok") is False and res_off.get("blocked") is True and res_off.get("reason") == DISABLED_REASON,
          f"privacy: inspect() отказывает при выключенном зрении: {res_off}")
    check(len(capture_calls) == 0 and len(llm.calls) == 0 and window_calls[0] == 0,
          "privacy: при выключенном зрении 0 вызовов window_fn, 0 захватов, 0 LLM")
    check(dv.prompt_block(iid) == "", "privacy: prompt_block пуст при выключенном зрении")

    # Проверяем приоритет: DESKTOP_VISION=1 включает при пустой настройке, но store=0 перебивает env
    os.environ["DESKTOP_VISION"] = "1"
    try:
        check(dv.is_enabled() is True, "privacy: DESKTOP_VISION=1 работает как fallback при пустом setting")
        store.set_setting("agi.desktop_vision", "0")
        check(dv.is_enabled() is False, "privacy: agi.desktop_vision=0 перебивает DESKTOP_VISION=1")
    finally:
        os.environ.pop("DESKTOP_VISION", None)
        store.set_setting("agi.desktop_vision", None)
    check(dv.is_enabled() is False, "privacy: после очистки снова ВЫКЛЮЧЕН по умолчанию")

    # =========================================================================
    # 3. Sensitive-window auto-blocklist (встроенный + пользовательский)
    # =========================================================================
    store.set_setting("agi.desktop_vision", "1")
    check(dv.is_enabled() is True, "setting agi.desktop_vision=1 включает Desktop Vision")

    sensitive_cases = [
        ("1Password", {"title": "1Password — Vault", "process": "1Password.exe", "pid": 10, "supported": True}),
        ("Incognito", {"title": "New Tab - Google Chrome (Incognito)", "process": "chrome.exe", "pid": 11, "supported": True}),
        ("Сбербанк", {"title": "СберБанк Онлайн — Переводы", "process": "msedge.exe", "pid": 12, "supported": True}),
        (".env", {"title": ".env — PUR — Visual Studio Code", "process": "Code.exe", "pid": 13, "supported": True}),
        ("KeePass process", {"title": "My Database", "process": "KeePassXC.exe", "pid": 14, "supported": True}),
        ("Госуслуги", {"title": "Портал Госуслуги — Документы", "process": "browser.exe", "pid": 15, "supported": True}),
        ("MetaMask", {"title": "MetaMask Notification", "process": "chrome.exe", "pid": 16, "supported": True}),
        ("id_rsa", {"title": "cat ~/.ssh/id_rsa", "process": "wt.exe", "pid": 17, "supported": True}),
    ]

    all_blocked_ok = True
    for label, win_obj in sensitive_cases:
        current_win.clear()
        current_win.update(win_obj)
        r = await dv.inspect(iid, question="посмотри")
        if not (
            r.get("ok") is False
            and r.get("blocked") is True
            and "приватное окно скрыто (" in str(r.get("reason") or "")
            and r.get("window", {}).get("title") == win_obj["title"]
        ):
            all_blocked_ok = False
            print(f"  ! failed block case {label}: {r}")
    check(all_blocked_ok, f"blocklist: все {len(sensitive_cases)} чувствительных окон заблокированы")
    check(len(capture_calls) == 0 and len(llm.calls) == 0,
          "blocklist: 0 захватов экрана и 0 вызовов LLM при заблокированных окнах")

    # Пользовательский блок-лист через store.setting("desktop.blocklist") (CSV и JSON) и DESKTOP_BLOCKLIST env
    store.set_setting("desktop.blocklist", json.dumps(["json-secret-app"], ensure_ascii=False))
    check(dv.is_blocked({"title": "Open json-secret-app", "process": "app.exe", "pid": 1, "supported": True}) == "json-secret-app",
          "custom blocklist (JSON array): корректно парсит JSON-список")
    store.set_setting("desktop.blocklist", "secret-corp, MyPrivateApp")
    current_win.clear()
    current_win.update({"title": "Internal Dashboard — Secret-Corp", "process": "chrome.exe", "pid": 18, "supported": True})
    r_custom = await dv.inspect(iid)
    check(r_custom.get("ok") is False and r_custom.get("blocked") is True and "secret-corp" in r_custom.get("reason", ""),
          f"custom blocklist (store): блокирует пользовательский паттерн ({r_custom.get('reason')})")

    os.environ["DESKTOP_BLOCKLIST"] = "tax-return-2026"
    try:
        current_win.clear()
        current_win.update({"title": "tax-return-2026.pdf", "process": "Acrobat.exe", "pid": 19, "supported": True})
        r_env_blk = await dv.inspect(iid)
        check(r_env_blk.get("ok") is False and r_env_blk.get("blocked") is True
              and "tax-return-2026" in r_env_blk.get("reason", ""),
              "custom blocklist (DESKTOP_BLOCKLIST env): блокирует паттерн из env")
    finally:
        os.environ.pop("DESKTOP_BLOCKLIST", None)
    check(len(capture_calls) == 0 and len(llm.calls) == 0,
          "custom blocklist: по-прежнему 0 захватов и 0 LLM-вызовов")

    st_blk = dv.status(iid)
    check(st_blk["blocked_count"] == len(sensitive_cases) + 2 and st_blk["last_window"] is None,
          f"privacy: blocked_count={st_blk['blocked_count']}, приватное окно не утекло в last_window")

    # =========================================================================
    # 4. Успешный захват -> vision LLM payload -> instances.state -> GlobalWorkspace -> prompt_block
    # =========================================================================
    current_win.clear()
    current_win.update({"title": "desktop.py — PUR — Visual Studio Code", "process": "Code.exe", "pid": 4242, "supported": True})
    res_ok = await dv.inspect(iid, window_only=True)
    check(
        res_ok.get("ok") is True
        and res_ok.get("cached") is False
        and res_ok.get("text") == llm.reply
        and res_ok.get("bytes") == len(frame_a)
        and res_ok.get("ts") == clock.time()
        and res_ok.get("window", {}).get("process") == "Code.exe",
        f"inspect(): успешный захват и описание ({res_ok})",
    )
    check(len(capture_calls) == 1 and capture_calls[-1]["window_only"] is True,
          "inspect(window_only=True): флаг window_only передан в capture_fn")
    check(len(llm.calls) == 1 and llm.calls[0][0] == "vision", "inspect(): вызвана роль 'vision'")

    # Проверяем точный OpenAI-совместимый multimodal payload (как в pur/senses.py)
    vision_msgs = llm.calls[0][1]
    content = vision_msgs[0]["content"]
    img_url = content[1]["image_url"]["url"]
    expected_prefix = "data:image/png;base64,"
    check(
        vision_msgs[0]["role"] == "user"
        and content[0]["type"] == "text"
        and "не выдумывай" in content[0]["text"].lower()
        and content[1]["type"] == "image_url"
        and img_url.startswith(expected_prefix)
        and base64.b64decode(img_url[len(expected_prefix):]) == frame_a,
        "vision payload: OpenAI multimodal image_url (base64 PNG совпадает байт-в-байт)",
    )

    # Проверяем GlobalWorkspace (slot="env", key="desktop", salience=0.65, ttl=600)
    ws_items = workspace.snapshot(iid, now=clock.time())
    ws_desktop = [it for it in ws_items if it["slot"] == "env" and it["key"] == "desktop"]
    check(
        len(ws_desktop) == 1
        and abs(ws_desktop[0]["salience"] - 0.65) < 1e-6
        and abs((ws_desktop[0]["expires_at"] - clock.time()) - 600.0) < 1e-6
        and "VS Code" in ws_desktop[0]["content"],
        f"GlobalWorkspace: обновлён slot='env', key='desktop', salience=0.65, ttl=600 ({ws_desktop})",
    )

    # Проверяем instances.state: лёгкая сводка без сырых PNG-байт/base64
    inst_state = store.get_state("instances", iid)
    desk_state = inst_state.get("desktop") or {}
    raw_state_json = json.dumps(inst_state, ensure_ascii=False)
    check(
        desk_state.get("text") == llm.reply
        and desk_state.get("window_process") == "Code.exe"
        and "iVBOR" not in raw_state_json
        and "data:image" not in raw_state_json,
        "instances.state: сохранена лёгкая сводка, сырой PNG/base64 не пишется в SQLite",
    )

    # Проверяем prompt_block() свежесть, max_chars и 10-минутное истечение
    pb_fresh = dv.prompt_block(iid, max_chars=260)
    check(bool(pb_fresh) and "VS Code" in pb_fresh and len(pb_fresh) <= 260,
          f"prompt_block(): свежий блок ({len(pb_fresh)} симв.): {pb_fresh[:90]}")
    pb_short = dv.prompt_block(iid, max_chars=60)
    check(len(pb_short) <= 60 and pb_short.endswith("…"), "prompt_block(): соблюдает max_chars")

    # Выключение зрения немедленно скрывает prompt_block
    store.set_setting("agi.desktop_vision", "0")
    check(dv.prompt_block(iid) == "", "privacy: выключение зрения немедленно очищает prompt_block()")
    store.set_setting("agi.desktop_vision", "1")

    # На границе 10 мин (600с) ещё свежий, на 601с — устарел!
    check(bool(dv.prompt_block(iid, now=clock.time() + 600)), "prompt_block(): ровно в 600с ещё свежий")
    check(dv.prompt_block(iid, now=clock.time() + 601) == "", "prompt_block(): после 10 мин (>600с) возвращает ''")

    # Восстановление после рестарта (новый DesktopVision читает instances.state)
    dv_restarted = DesktopVision(store, clock, llm=llm, capture_fn=fake_capture, window_fn=fake_window)
    check(bool(dv_restarted.prompt_block(iid)), "restart: новый DesktopVision подхватывает свежую сводку из instances.state")

    # =========================================================================
    # 5. Rate limit + Pixel-hash dedup (PIXEL_DEDUP)
    # =========================================================================
    # Внутри 15s (rate limit): без нового вопроса не захватывает и не зовёт LLM
    clock.advance(5)
    c_before, l_before = len(capture_calls), len(llm.calls)
    r_rl = await dv.inspect(iid)
    check(
        r_rl.get("ok") is True and r_rl.get("cached") is True and r_rl.get("rate_limited") is True
        and len(capture_calls) == c_before and len(llm.calls) == l_before,
        "rate limit (<15s): отдаёт кэш без захвата и без LLM",
    )

    # После 15s, тот же кадр, без вопроса -> захватывает, хэш совпал -> cached=True, 0 новых LLM!
    clock.advance(20)
    c_before, l_before = len(capture_calls), len(llm.calls)
    r_dedup = await dv.inspect(iid)
    check(
        r_dedup.get("ok") is True and r_dedup.get("cached") is True and not r_dedup.get("rate_limited")
        and len(capture_calls) == c_before + 1 and len(llm.calls) == l_before,
        "PIXEL_DEDUP: идентичный кадр без вопроса -> cached=True, 0 доп. вызовов LLM",
    )

    # Идентичный кадр, НО с новым явным вопросом -> ОБЯЗАН вызвать LLM!
    llm.reply = "На экране 42-я строка с проверкой PNG-сигнатуры."
    l_before = len(llm.calls)
    r_q = await dv.inspect(iid, question="какая строка выделена?")
    check(
        r_q.get("ok") is True and r_q.get("cached") is False and r_q.get("text") == llm.reply
        and len(llm.calls) == l_before + 1
        and "какая строка выделена?" in llm.calls[-1][1][0]["content"][0]["text"],
        "PIXEL_DEDUP: идентичный кадр С новым вопросом -> вызывает LLM с текстом вопроса",
    )

    # =========================================================================
    # 6. auto_tick gating (auto_sec=0, asleep=True, interval, unchanged frame, new frame)
    # =========================================================================
    check(dv.auto_interval_sec() == 0, "auto_interval_sec: по умолчанию 0 (выкл)")
    c_before, l_before = len(capture_calls), len(llm.calls)
    check(await dv.auto_tick(iid, asleep=False) is None and len(capture_calls) == c_before,
          "auto_tick: при auto_sec=0 выключен (0 захватов)")

    # Проверка клампа auto_interval_sec [30..600]
    store.set_setting("desktop.auto_sec", "10")
    check(dv.auto_interval_sec() == 30, "auto_interval_sec: кламп снизу 10 -> 30")
    store.set_setting("desktop.auto_sec", "9999")
    check(dv.auto_interval_sec() == 600, "auto_interval_sec: кламп сверху 9999 -> 600")
    store.set_setting("desktop.auto_sec", "60")
    check(dv.auto_interval_sec() == 60, "auto_interval_sec: 60 -> 60")

    # Во сне (asleep=True) НИКОГДА не снимает!
    active_frame[0] = frame_b
    c_before, l_before = len(capture_calls), len(llm.calls)
    check(await dv.auto_tick(iid, asleep=True) is None and len(capture_calls) == c_before and len(llm.calls) == l_before,
          "auto_tick: при asleep=True никогда не снимает (0 захватов, 0 LLM)")

    # Бодрствует, новый кадр -> срабатывает!
    llm.reply = "Открыта игра Minecraft, персонаж стоит у верстака."
    r_auto1 = await dv.auto_tick(iid, asleep=False, active_chat=True)
    check(
        r_auto1 is not None and r_auto1.get("ok") is True and r_auto1.get("text") == llm.reply
        and len(llm.calls) == l_before + 1,
        f"auto_tick: при включении и бодрствовании снимает новый кадр ({r_auto1})",
    )

    # Интервал не истёк -> None (0 захватов)
    clock.advance(30)
    c_before, l_before = len(capture_calls), len(llm.calls)
    check(await dv.auto_tick(iid, asleep=False) is None and len(capture_calls) == c_before,
          "auto_tick: не снимает до истечения интервала (30с < 60с)")

    # Интервал истёк, но кадр НЕ изменился -> молча пропускает (0 LLM!)
    clock.advance(35)
    c_before, l_before = len(capture_calls), len(llm.calls)
    check(await dv.auto_tick(iid, asleep=False) is None
          and len(capture_calls) == c_before + 1 and len(llm.calls) == l_before,
          "auto_tick: неизменённый кадр молча пропущен (0 LLM-вызовов)")

    # Интервал истёк, приватное окно -> молча пропускает (0 захватов, 0 LLM!)
    clock.advance(65)
    current_win.clear()
    current_win.update({"title": "Bitwarden Vault", "process": "Bitwarden.exe", "pid": 99, "supported": True})
    c_before, l_before = len(capture_calls), len(llm.calls)
    check(await dv.auto_tick(iid, asleep=False) is None
          and len(capture_calls) == c_before and len(llm.calls) == l_before,
          "auto_tick: приватное окно пропускается без захвата и LLM")

    # =========================================================================
    # 7. status() ключи и счётчики
    # =========================================================================
    st = dv.status(iid)
    expected_keys = {
        "enabled",
        "supported",
        "auto_interval_sec",
        "window_only",
        "blocklist_count",
        "last_ts",
        "last_window",
        "last_text",
        "blocked_count",
        "captures_count",
    }
    check(expected_keys.issubset(st.keys()), f"status(): все обязательные ключи на месте ({sorted(st.keys())})")
    check(
        st["enabled"] is True
        and st["supported"] is True
        and st["auto_interval_sec"] == 60
        and st["blocklist_count"] >= len(DEFAULT_BLOCKLIST)
        and st["captures_count"] == 3
        and st["blocked_count"] == len(sensitive_cases) + 3
        and st["last_text"] == "Открыта игра Minecraft, персонаж стоит у верстака.",
        f"status(): корректные значения счётчиков и последней сводки ({st})",
    )

    # =========================================================================
    # 8. Graceful handling: missing vision LLM, LLM error, capture failure, non-Windows fallback
    # =========================================================================
    current_win.clear()
    current_win.update({"title": "YouTube — Lo-Fi", "process": "chrome.exe", "pid": 55, "supported": True})
    clock.advance(120)

    # 8a. llm=None
    dv_no_llm = DesktopVision(store, clock, llm=None, capture_fn=fake_capture, window_fn=fake_window)
    r_nollm = await dv_no_llm.inspect(iid, question="что там?")
    check(r_nollm.get("ok") is False and r_nollm.get("blocked") is False and "vision" in r_nollm.get("reason", "").lower(),
          f"missing llm=None: корректный отказ без падения ({r_nollm})")

    # 8b. empty vision chain
    llm_empty = FakeVisionLLM()
    llm_empty.has_vision = False
    dv_empty_chain = DesktopVision(store, clock, llm=llm_empty, capture_fn=fake_capture, window_fn=fake_window)
    r_echain = await dv_empty_chain.inspect(iid, question="что там?")
    check(r_echain.get("ok") is False and "vision" in r_echain.get("reason", "").lower() and len(llm_empty.calls) == 0,
          f"missing vision chain: корректный отказ ({r_echain})")

    # 8c. vision LLM exception
    llm_err = FakeVisionLLM()
    llm_err.fail = True
    dv_err = DesktopVision(store, clock, llm=llm_err, capture_fn=fake_capture, window_fn=fake_window)
    r_err = await dv_err.inspect(iid, question="что там?")
    check(r_err.get("ok") is False and "vision backend error" in r_err.get("reason", ""),
          f"vision LLM exception: обработана без краша ({r_err})")

    # 8d. capture failure (returns None or raises)
    dv_cap_none = DesktopVision(store, clock, llm=llm, capture_fn=lambda: None, window_fn=fake_window)
    r_cap_none = await dv_cap_none.inspect(iid, question="что там?")
    check(r_cap_none.get("ok") is False and r_cap_none.get("blocked") is False,
          f"capture failure (None): обработана чисто ({r_cap_none})")

    def _boom_capture():
        raise OSError("GDI unavailable")

    dv_cap_exc = DesktopVision(store, clock, llm=llm, capture_fn=_boom_capture, window_fn=fake_window)
    r_cap_exc = await dv_cap_exc.inspect(iid, question="что там?")
    check(r_cap_exc.get("ok") is False and r_cap_exc.get("blocked") is False,
          f"capture failure (exception): обработана чисто ({r_cap_exc})")

    # 8e. Non-Windows fallback
    orig_platform = sys.platform
    try:
        sys.platform = "linux"
        win_linux = get_active_window()
        cap_linux = capture_screen_png()
        dv_linux = DesktopVision(store, clock, llm=llm)
        st_linux = dv_linux.status(iid)
        check(
            win_linux == {"title": "", "process": "", "pid": 0, "supported": False}
            and cap_linux is None
            and st_linux["supported"] is False,
            f"non-Windows fallback: win={win_linux}, cap={cap_linux}, supported={st_linux['supported']}",
        )
    finally:
        sys.platform = orig_platform

    store.close()
    passed = sum(ok)
    print(f"\nИТОГО: {passed}/{len(ok)}")
    if not all(ok):
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
