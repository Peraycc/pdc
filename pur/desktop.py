"""Приватное «зрение рабочего стола» (Desktop Vision) для Пур.

Позволяет Пур видеть экран пользователя по запросу (/screen) или периодически (auto_tick),
со строгими гарантиями приватности:
- по умолчанию ВЫКЛЮЧЕНО (agi.desktop_vision / DESKTOP_VISION=0);
- автоматический блок-лист чувствительных окон (менеджеры паролей, банки, инкогнито,
  криптокошельки, .env, ключи) — при совпадении не делает скриншот и не зовёт LLM;
- никогда не снимает экран во сне (auto_tick при asleep=True);
- нулевая зависимость от Pillow/mss: чистый ctypes Win32 GDI + stdlib PNG encoder (struct+zlib)
  с опциональным fallback на ffmpeg (gdigrab) и чистым DI для кроссплатформенных тестов;
- не хранит сырые PNG-байты в SQLite — только краткое текстовое описание и метаданные.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import inspect
import json
import logging
import os
import re
import struct
import subprocess
import sys
import zlib
from typing import Any, Callable

from . import config
from .senses import ffmpeg_path
from .textutil import ago

log = logging.getLogger("desktop")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DEFAULT_MAX_WIDTH = 1280
DEFAULT_MIN_INTERVAL_SEC = 15.0
OBS_TTL_SEC = 600.0
AUTO_INTERVAL_MIN = 30
AUTO_INTERVAL_MAX = 600

_TRUTHY_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSY_STRINGS = frozenset({"0", "false", "no", "off", ""})

DEFAULT_BLOCKLIST: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "proton pass",
    "incognito",
    "inprivate",
    "приватн",
    "инкогнито",
    "password",
    "пароль",
    "сбер",
    "sberbank",
    "тинькофф",
    "t-bank",
    "tbank",
    "альфа-банк",
    "втб",
    "gosuslugi",
    "госуслуги",
    "metamask",
    "phantom",
    "ledger",
    "trezor",
    "wallet",
    "seed phrase",
    ".env",
    "id_rsa",
    "private key",
    "keychain",
    "credential",
)

SCREEN_PROMPT = (
    "Ты — глаза персонажа, который смотрит на экран компьютера пользователя. "
    "Коротко опиши в 1–3 фактических предложениях, что сейчас на экране "
    "(игра, код, видео, браузер, чат и т.п.) и что именно происходит. "
    "Без вступлений и лишней воды. Если мелкий текст не читается — не выдумывай его."
)

DISABLED_REASON = "зрение рабочего стола выключено (включи в Пульте или DESKTOP_VISION=1)"


# ---------------------------------------------------------------------------
# Pure-Python stdlib PNG encoder & nearest-neighbor RGB downscaler
# ---------------------------------------------------------------------------

def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    body = chunk_type + data
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + body + struct.pack("!I", crc)


def encode_rgb_png(width: int, height: int, rgb_bytes: bytes | bytearray | memoryview) -> bytes:
    """Кодировать 24-битный RGB-буфер в валидный PNG средствами stdlib (struct + zlib)."""
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid PNG dimensions: {w}x{h}")
    stride = w * 3
    expected = stride * h
    if len(rgb_bytes) != expected:
        raise ValueError(f"rgb_bytes length {len(rgb_bytes)} != expected {expected} ({w}x{h}x3)")

    mv = memoryview(rgb_bytes)
    raw = bytearray(h * (stride + 1))
    dst = 0
    for y in range(h):
        raw[dst] = 0  # filter type 0 (None)
        src = y * stride
        raw[dst + 1 : dst + 1 + stride] = mv[src : src + stride]
        dst += stride + 1

    ihdr = _png_chunk(b"IHDR", struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0))
    idat = _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
    iend = _png_chunk(b"IEND", b"")
    return PNG_SIGNATURE + ihdr + idat + iend


def downscale_rgb(
    w: int,
    h: int,
    rgb: bytes | bytearray | memoryview,
    max_width: int = DEFAULT_MAX_WIDTH,
) -> tuple[int, int, bytes]:
    """Уменьшить RGB-буфер методом ближайшего соседа, если ширина превышает max_width."""
    src_w = int(w)
    src_h = int(h)
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"invalid RGB dimensions: {src_w}x{src_h}")
    src_stride = src_w * 3
    if len(rgb) != src_stride * src_h:
        raise ValueError(f"rgb length {len(rgb)} != expected {src_stride * src_h}")

    if max_width <= 0 or src_w <= max_width:
        return src_w, src_h, bytes(rgb)

    new_w = int(max_width)
    new_h = max(1, int(round(src_h * new_w / src_w)))
    x_offs = [((x * src_w) // new_w) * 3 for x in range(new_w)]

    src_bytes = bytes(rgb)
    out_rows: list[bytes] = []
    cached_sy = -1
    cached_row = b""
    for y in range(new_h):
        sy = (y * src_h) // new_h
        if sy != cached_sy:
            base = sy * src_stride
            row = src_bytes[base : base + src_stride]
            cached_row = b"".join(row[o : o + 3] for o in x_offs)
            cached_sy = sy
        out_rows.append(cached_row)
    return new_w, new_h, b"".join(out_rows)


# ---------------------------------------------------------------------------
# Zero-dependency Windows active window & screen capture (ctypes Win32 + ffmpeg fallback)
# ---------------------------------------------------------------------------

def _unsupported_window() -> dict[str, Any]:
    return {"title": "", "process": "", "pid": 0, "supported": False}


def get_active_window() -> dict[str, Any]:
    """Определить активное окно ОС: {title, process, pid, supported}.

    На Windows использует Win32 ctypes (GetForegroundWindow/GetWindowTextW/QueryFullProcessImageNameW).
    На других платформах или в headless-сессии безопасно возвращает supported=False.
    """
    if sys.platform != "win32":
        return _unsupported_window()
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"title": "", "process": "", "pid": 0, "supported": True}

        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()

        pid_val = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)

        process = ""
        if pid > 0:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if hproc:
                try:
                    pbuf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(len(pbuf))
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(size)):
                        process = os.path.basename(pbuf.value)
                finally:
                    kernel32.CloseHandle(hproc)

        return {"title": title, "process": process, "pid": pid, "supported": True}
    except Exception as e:
        log.debug("get_active_window fallback: %s", e)
        return _unsupported_window()


def _capture_gdi_png(max_width: int = DEFAULT_MAX_WIDTH, window_only: bool = False) -> bytes | None:
    """Сделать снимок экрана или активного окна через Win32 GDI и закодировать в PNG."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    SM_CXSCREEN = 0
    SM_CYSCREEN = 1
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79
    SRCCOPY = 0x00CC0020
    CAPTUREBLT = 0x40000000
    BI_RGB = 0
    DIB_RGB_COLORS = 0

    left = 0
    top = 0
    width = int(user32.GetSystemMetrics(SM_CXSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYSCREEN))

    if window_only:
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                vleft = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
                vtop = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
                vw = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
                vh = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
                rl, rt, rr, rb = rect.left, rect.top, rect.right, rect.bottom
                if vw > 0 and vh > 0:
                    rl = max(vleft, rl)
                    rt = max(vtop, rt)
                    rr = min(vleft + vw, rr)
                    rb = min(vtop + vh, rb)
                if rr - rl > 0 and rb - rt > 0:
                    left, top, width, height = rl, rt, rr - rl, rb - rt

    if width <= 0 or height <= 0:
        return None

    hdc_screen = None
    hdc_mem = None
    hbmp = None
    old_bmp = None
    hgdi_error = ctypes.c_void_p(-1).value
    try:
        hdc_screen = user32.GetDC(0)
        if not hdc_screen:
            return None
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            return None
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
        if not hbmp:
            return None
        old_bmp = gdi32.SelectObject(hdc_mem, hbmp)
        if not old_bmp or old_bmp == hgdi_error:
            old_bmp = None
            return None

        if not gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, SRCCOPY | CAPTUREBLT):
            if not gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, SRCCOPY):
                return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines <= 0:
            return None
        raw_bgra = buf.raw
    finally:
        if hdc_mem and old_bmp:
            gdi32.SelectObject(hdc_mem, old_bmp)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        if hdc_screen:
            user32.ReleaseDC(0, hdc_screen)

    rgb = bytearray(width * height * 3)
    rgb[0::3] = raw_bgra[2::4]
    rgb[1::3] = raw_bgra[1::4]
    rgb[2::3] = raw_bgra[0::4]

    dw, dh, scaled_rgb = downscale_rgb(width, height, rgb, max_width=max_width)
    return encode_rgb_png(dw, dh, scaled_rgb)


def _capture_ffmpeg_png(max_width: int = DEFAULT_MAX_WIDTH, window_only: bool = False) -> bytes | None:
    """Резервный захват экрана через ffmpeg (-f gdigrab), если GDI недоступен."""
    if sys.platform != "win32":
        return None
    exe = ffmpeg_path()
    if not exe:
        return None
    mw = max(64, int(max_width)) if max_width and max_width > 0 else DEFAULT_MAX_WIDTH
    cmd = [
        exe,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "gdigrab",
        "-framerate",
        "1",
        "-i",
        "desktop",
        "-frames:v",
        "1",
        "-vf",
        f"scale='min({mw},iw)':-2",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=10, check=False)
        if proc.returncode == 0 and proc.stdout.startswith(PNG_SIGNATURE):
            return proc.stdout
    except Exception as e:
        log.debug("ffmpeg gdigrab fallback failed: %s", e)
    return None


def capture_screen_png(max_width: int = DEFAULT_MAX_WIDTH, window_only: bool = False) -> bytes | None:
    """Снять экран (или активное окно при window_only=True) в компактный PNG.

    На Windows использует Win32 GDI -> downscale_rgb -> encode_rgb_png,
    с резервным fallback на ffmpeg (gdigrab). На других ОС возвращает None.
    """
    if sys.platform != "win32":
        return None
    try:
        png = _capture_gdi_png(max_width=max_width, window_only=window_only)
        if png:
            return png
    except Exception as e:
        log.warning("GDI capture failed: %s", str(e)[:200])
    return _capture_ffmpeg_png(max_width=max_width, window_only=window_only)


# ---------------------------------------------------------------------------
# Helpers for parsing settings & formatting labels
# ---------------------------------------------------------------------------

def _parse_patterns(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(x) for x in raw]
    else:
        s = str(raw).strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    items = [str(x) for x in parsed]
                else:
                    items = re.split(r"[,;\r\n]+", s)
            except ValueError:
                items = re.split(r"[,;\r\n]+", s)
        else:
            items = re.split(r"[,;\r\n]+", s)
    return [p.strip().lower() for p in items if p and p.strip()]


def _normalize_window(win: Any) -> dict[str, Any]:
    if not isinstance(win, dict):
        return _unsupported_window()
    return {
        "title": str(win.get("title") or "").strip(),
        "process": str(win.get("process") or "").strip(),
        "pid": int(win.get("pid") or 0),
        "supported": bool(win.get("supported", False)),
    }


def _window_label(win: dict[str, Any] | None, max_len: int = 72) -> str:
    if not isinstance(win, dict):
        return ""
    title = " ".join(str(win.get("title") or "").split()).strip()
    proc = str(win.get("process") or "").strip()
    if title and proc:
        raw = f"{title} ({proc})"
    else:
        raw = title or proc
    if len(raw) > max_len:
        return raw[: max_len - 1].rstrip() + "…"
    return raw


def _invoke_capture_fn(fn: Callable[..., Any], max_width: int, window_only: bool) -> Any:
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kw: dict[str, Any] = {}
        if has_var_kw or "max_width" in params:
            kw["max_width"] = max_width
        if has_var_kw or "window_only" in params:
            kw["window_only"] = window_only
        return fn(**kw)
    except (TypeError, ValueError):
        return fn(max_width=max_width, window_only=window_only)


# ---------------------------------------------------------------------------
# DesktopVision
# ---------------------------------------------------------------------------

class DesktopVision:
    """Приватный модуль наблюдения за экраном рабочего стола пользователя."""

    def __init__(
        self,
        store: Any,
        clock: Any,
        llm: Any = None,
        *,
        capture_fn: Callable[..., Any] | None = None,
        window_fn: Callable[[], dict[str, Any]] | None = None,
        workspace: Any = None,
        min_interval_sec: float = DEFAULT_MIN_INTERVAL_SEC,
        max_width: int = DEFAULT_MAX_WIDTH,
    ):
        self.store = store
        self.clock = clock
        self.llm = llm
        self._capture_fn = capture_fn if capture_fn is not None else capture_screen_png
        self._window_fn = window_fn if window_fn is not None else get_active_window
        self._custom_capture = capture_fn is not None
        self.workspace = workspace
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.max_width = int(max_width) if max_width and max_width > 0 else DEFAULT_MAX_WIDTH

        self._obs: dict[int, dict[str, Any]] = {}
        self._last_iid: int | None = None
        self._last_auto_ts: dict[int, float] = {}
        self._blocked_count: int = 0
        self._captures_count: int = 0

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    # ---------- настройки и приватность ----------

    def is_enabled(self) -> bool:
        """Включено ли зрение рабочего стола. По умолчанию СТРОГО выключено."""
        raw = self.store.setting("agi.desktop_vision") if self.store is not None else None
        if raw is None:
            raw = config.env("DESKTOP_VISION", "0")
        return str(raw).strip().lower() in _TRUTHY_STRINGS

    def set_enabled(self, enabled: bool) -> bool:
        val = "1" if enabled else "0"
        if self.store is not None and hasattr(self.store, "set_setting"):
            self.store.set_setting("agi.desktop_vision", val)
        return self.is_enabled()

    def is_supported(self) -> bool:
        return True if self._custom_capture else (sys.platform == "win32")

    def is_window_only(self) -> bool:
        raw = self.store.setting("desktop.window_only") if self.store is not None else None
        if raw is None:
            raw = config.env("DESKTOP_WINDOW_ONLY", "0")
        return str(raw).strip().lower() in _TRUTHY_STRINGS

    def auto_interval_sec(self) -> int:
        """Интервал авто-наблюдения в секундах: 0 (выкл) или [30..600]."""
        raw = self.store.setting("desktop.auto_sec") if self.store is not None else None
        if raw is None:
            raw = config.env("DESKTOP_AUTO_SEC", "0")
        try:
            n = int(float(str(raw).strip()))
        except (TypeError, ValueError):
            return 0
        if n <= 0:
            return 0
        return max(AUTO_INTERVAL_MIN, min(AUTO_INTERVAL_MAX, n))

    def blocklist(self) -> list[str]:
        """Активный список паттернов приватных окон (DEFAULT_BLOCKLIST + env + store)."""
        seen: set[str] = set()
        out: list[str] = []
        sources = [
            list(DEFAULT_BLOCKLIST),
            _parse_patterns(config.env("DESKTOP_BLOCKLIST", "")),
            _parse_patterns(self.store.setting("desktop.blocklist") if self.store is not None else None),
        ]
        for group in sources:
            for item in group:
                p = str(item).strip().lower()
                if p and p not in seen:
                    seen.add(p)
                    out.append(p)
        return out

    def is_blocked(self, win: dict[str, Any] | None) -> str:
        """Проверить окно по блок-листу. Возвращает совпавший паттерн или пустую строку."""
        if not isinstance(win, dict):
            return ""
        title = str(win.get("title") or "").lower()
        proc = str(win.get("process") or "").lower()
        if not title and not proc:
            return ""
        for pat in self.blocklist():
            if pat in title or pat in proc:
                return pat
        return ""

    # ---------- внутренние помощники ----------

    def _get_window(self) -> dict[str, Any]:
        try:
            return _normalize_window(self._window_fn())
        except Exception as e:
            log.debug("window_fn failed: %s", e)
            return _unsupported_window()

    async def _capture(self, *, max_width: int, window_only: bool) -> bytes | None:
        try:
            if not self._custom_capture:
                res = await asyncio.to_thread(capture_screen_png, max_width, window_only)
            else:
                res = _invoke_capture_fn(self._capture_fn, max_width, window_only)
                if inspect.isawaitable(res):
                    res = await res
            if isinstance(res, (bytes, bytearray)) and len(res) > 0:
                return bytes(res)
            return None
        except Exception as e:
            log.warning("ошибка захвата экрана: %s", str(e)[:200])
            return None

    def _get_obs(self, iid: int | None) -> dict[str, Any] | None:
        if iid is None:
            if self._last_iid is not None and self._last_iid in self._obs:
                return self._obs[self._last_iid]
            if self._obs:
                return max(self._obs.values(), key=lambda x: float(x.get("ts", 0.0)))
            return None
        if iid in self._obs:
            return self._obs[iid]
        if self.store is not None and hasattr(self.store, "get_state"):
            try:
                st = self.store.get_state("instances", iid)
                saved = st.get("desktop") if isinstance(st, dict) else None
                if isinstance(saved, dict) and saved.get("text"):
                    obs = {
                        "ts": float(saved.get("ts") or 0.0),
                        "window": {
                            "title": str(saved.get("window_title") or ""),
                            "process": str(saved.get("window_process") or ""),
                            "pid": 0,
                            "supported": self.is_supported(),
                        },
                        "text": str(saved.get("text") or ""),
                        "hash": str(saved.get("hash") or ""),
                        "bytes": int(saved.get("bytes") or 0),
                    }
                    self._obs[iid] = obs
                    return obs
            except Exception:
                pass
        return None

    def _save_obs(self, iid: int, obs: dict[str, Any], t: float) -> None:
        self._obs[iid] = obs
        self._last_iid = iid

        if self.store is not None and hasattr(self.store, "patch_state"):
            try:
                state_summary = {
                    "ts": t,
                    "window_title": str(obs["window"].get("title") or "")[:160],
                    "window_process": str(obs["window"].get("process") or "")[:80],
                    "text": str(obs.get("text") or "")[:320],
                    "hash": str(obs.get("hash") or ""),
                    "bytes": int(obs.get("bytes") or 0),
                }
                self.store.patch_state("instances", iid, desktop=state_summary)
            except Exception as e:
                log.debug("desktop state persist skipped: %s", e)

        if self.workspace is not None:
            try:
                wlabel = _window_label(obs["window"], max_len=60)
                content = f"экран ({wlabel}): {obs['text']}" if wlabel else f"экран: {obs['text']}"
                self.workspace.put(
                    iid,
                    "env",
                    "desktop",
                    content[:240],
                    salience=0.65,
                    ttl_sec=OBS_TTL_SEC,
                    now=t,
                )
            except Exception as e:
                log.warning("desktop workspace update failed: %s", str(e)[:160])

    def _vision_available(self) -> bool:
        if self.llm is None:
            return False
        if hasattr(self.llm, "chain"):
            try:
                return bool(self.llm.chain("vision"))
            except Exception:
                return False
        return hasattr(self.llm, "chat")

    async def _describe_png(self, png: bytes, win: dict[str, Any], question: str = "") -> tuple[str | None, str]:
        if not self._vision_available():
            return None, "vision-модель не настроена"

        prompt_parts = [SCREEN_PROMPT]
        wlabel = _window_label(win, max_len=90)
        if wlabel:
            prompt_parts.append(f"Активное окно: {wlabel}.")
        if question:
            prompt_parts.append(f"Вопрос пользователя: {question}")
        prompt = "\n".join(prompt_parts)

        b64 = base64.b64encode(png).decode("ascii")
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]
        try:
            raw = await self.llm.chat(
                "vision",
                [{"role": "user", "content": content}],
                max_tokens=800,
                temperature=0.2,
            )
        except Exception as e:
            log.warning("vision-модель не смогла описать экран: %s", str(e)[:200])
            return None, f"не удалось описать экран: {str(e)[:160]}"

        desc = " ".join(str(raw or "").split()).strip()[:600]
        if not desc:
            return None, "vision-модель вернула пустой ответ"
        return desc, ""

    # ---------- публичный API ----------

    async def inspect(
        self,
        iid: int,
        question: str = "",
        *,
        window_only: bool | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Снять экран (с проверками приватности, rate-limit и pixel-dedup) и описать через vision LLM."""
        if not self.is_enabled():
            return {
                "ok": False,
                "blocked": True,
                "reason": DISABLED_REASON,
            }

        t = self._now(now)
        win = self._get_window()
        matched = self.is_blocked(win)
        if matched:
            self._blocked_count += 1
            return {
                "ok": False,
                "blocked": True,
                "reason": f"приватное окно скрыто ({matched})",
                "window": win,
            }

        q = " ".join(str(question or "").split()).strip()
        prev = self._get_obs(iid)

        # Rate limit для ручных запросов без нового вопроса
        if not q and prev is not None and prev.get("text"):
            elapsed = t - float(prev.get("ts", 0.0))
            if 0.0 <= elapsed < self.min_interval_sec:
                return {
                    "ok": True,
                    "window": prev["window"],
                    "text": prev["text"],
                    "cached": True,
                    "rate_limited": True,
                    "ts": float(prev["ts"]),
                    "bytes": int(prev.get("bytes") or 0),
                }

        use_window_only = self.is_window_only() if window_only is None else bool(window_only)
        png = await self._capture(max_width=self.max_width, window_only=use_window_only)
        if not png:
            return {
                "ok": False,
                "blocked": False,
                "reason": "не удалось сделать снимок экрана",
                "window": win,
            }

        digest = hashlib.sha256(png).hexdigest()

        # PIXEL_DEDUP: идентичный кадр без нового вопроса -> переиспользуем кэш без LLM-вызова
        if not q and prev is not None and prev.get("hash") == digest and prev.get("text"):
            refreshed = {
                "ts": t,
                "window": {
                    "title": win["title"][:160],
                    "process": win["process"][:80],
                    "pid": win["pid"],
                    "supported": win["supported"],
                },
                "text": prev["text"],
                "hash": digest,
                "bytes": len(png),
            }
            self._save_obs(iid, refreshed, t)
            return {
                "ok": True,
                "window": refreshed["window"],
                "text": refreshed["text"],
                "cached": True,
                "ts": t,
                "bytes": len(png),
            }

        desc, err = await self._describe_png(png, win, question=q)
        if not desc:
            return {
                "ok": False,
                "blocked": False,
                "reason": err,
                "window": win,
            }

        self._captures_count += 1
        obs = {
            "ts": t,
            "window": {
                "title": win["title"][:160],
                "process": win["process"][:80],
                "pid": win["pid"],
                "supported": win["supported"],
            },
            "text": desc,
            "hash": digest,
            "bytes": len(png),
        }
        self._save_obs(iid, obs, t)
        log.info("экран (%s): %s", _window_label(obs["window"], 40) or "desktop", desc[:100])
        return {
            "ok": True,
            "window": obs["window"],
            "text": desc,
            "cached": False,
            "ts": t,
            "bytes": len(png),
        }

    async def auto_tick(
        self,
        iid: int,
        *,
        asleep: bool = False,
        active_chat: bool = False,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Периодическое авто-наблюдение за экраном.

        Работает только при включённом зрении, auto_interval_sec >= 30, бодрствовании
        и истечении интервала; неизменённые кадры и приватные окна пропускает молча.
        """
        _ = active_chat
        if not self.is_enabled() or asleep:
            return None
        interval = self.auto_interval_sec()
        if interval < AUTO_INTERVAL_MIN:
            return None

        t = self._now(now)
        last_auto = self._last_auto_ts.get(iid)
        if last_auto is not None and (t - last_auto) < interval:
            return None
        self._last_auto_ts[iid] = t

        win = self._get_window()
        if self.is_blocked(win):
            self._blocked_count += 1
            return None

        png = await self._capture(max_width=self.max_width, window_only=self.is_window_only())
        if not png:
            return None

        digest = hashlib.sha256(png).hexdigest()
        prev = self._get_obs(iid)
        if prev is not None and prev.get("hash") == digest:
            return None

        desc, _ = await self._describe_png(png, win, question="")
        if not desc:
            return None

        self._captures_count += 1
        obs = {
            "ts": t,
            "window": {
                "title": win["title"][:160],
                "process": win["process"][:80],
                "pid": win["pid"],
                "supported": win["supported"],
            },
            "text": desc,
            "hash": digest,
            "bytes": len(png),
        }
        self._save_obs(iid, obs, t)
        log.info("авто-экран (%s): %s", _window_label(obs["window"], 40) or "desktop", desc[:100])
        return {
            "ok": True,
            "window": obs["window"],
            "text": desc,
            "cached": False,
            "ts": t,
            "bytes": len(png),
        }

    def prompt_block(self, iid: int, now: float | None = None, max_chars: int = 260) -> str:
        """Компактный блок о текущем экране для Mind.system_prompt() (пусто, если выкл или >10 мин)."""
        if not self.is_enabled() or max_chars <= 0:
            return ""
        obs = self._get_obs(iid)
        if not obs or not obs.get("text"):
            return ""
        t = self._now(now)
        age = t - float(obs.get("ts", 0.0))
        if age > OBS_TTL_SEC:
            return ""
        if age < 0.0:
            age = 0.0

        wlabel = _window_label(obs.get("window"), max_len=50)
        age_str = ago(age)
        if wlabel:
            prefix = f"НА ЭКРАНЕ ПОЛЬЗОВАТЕЛЯ ({wlabel}, {age_str}): "
        else:
            prefix = f"НА ЭКРАНЕ ПОЛЬЗОВАТЕЛЯ ({age_str}): "
        text = prefix + str(obs["text"]).strip()
        if len(text) > max_chars:
            if max_chars <= 1:
                return text[:max_chars]
            text = text[: max_chars - 1].rstrip() + "…"
        return text

    def status(self, iid: int | None = None, now: float | None = None) -> dict[str, Any]:
        """Статус модуля для Пульта и команды /screen status."""
        t = self._now(now)
        obs = self._get_obs(iid)
        last_ts = float(obs["ts"]) if obs and obs.get("ts") is not None else None
        age_sec = round(max(0.0, t - last_ts), 1) if last_ts is not None else None
        return {
            "enabled": self.is_enabled(),
            "supported": self.is_supported(),
            "auto_interval_sec": self.auto_interval_sec(),
            "window_only": self.is_window_only(),
            "blocklist_count": len(self.blocklist()),
            "last_ts": last_ts,
            "last_window": dict(obs["window"]) if obs and isinstance(obs.get("window"), dict) else None,
            "last_text": str(obs["text"]) if obs and obs.get("text") else "",
            "blocked_count": self._blocked_count,
            "captures_count": self._captures_count,
            "age_sec": age_sec,
            "fresh": bool(last_ts is not None and (t - last_ts) <= OBS_TTL_SEC),
        }
