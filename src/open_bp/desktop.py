"""Standalone narrow-sidebar desktop shell for Open BP Assistant.

Docks cleanly beside the game window as a slim vertical sidebar (zero browser
tabs, zero address bar, DPI-aware geometry, always-on-top toggle, clean exit).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .server import create_server
from .vision import list_capture_windows


APP_TITLE = "Open BP"


def _dpi_scale() -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        dpi = int(ctypes.windll.user32.GetDpiForSystem())
        if dpi >= 96:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _screen_size() -> tuple[int, int]:
    if sys.platform != "win32":
        return 1920, 1080
    try:
        user32 = ctypes.windll.user32
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    except Exception:
        return 1920, 1080


def compute_initial_geometry(width: int = 380, height: int = 760) -> tuple[int, int, int, int]:
    """Dock a slim vertical sidebar right beside a detected game window."""
    scale = _dpi_scale()
    sw, sh = _screen_size()  # physical pixels after DPI awareness
    phys_w = int(round(width * scale))
    phys_h = int(round(height * scale))
    x = max(8, sw - phys_w - 16)
    y = max(24, (sh - phys_h) // 2)

    try:
        games = [win for win in list_capture_windows() if win.get("is_game") and not win.get("minimized")]
        if games:
            gx0, gy0, gx1, gy1 = games[0]["box"]
            game_h = max(int(round(560 * scale)), gy1 - gy0 + int(round(36 * scale)))
            phys_h = min(sh - 80, max(int(round(620 * scale)), min(game_h, int(round(820 * scale)))))
            if sw - gx1 >= phys_w + 8:
                x = gx1 + 6
                y = max(12, min(gy0 - int(round(36 * scale)), sh - phys_h - 48))
            elif gx0 >= phys_w + 8:
                x = max(6, gx0 - phys_w - 6)
                y = max(12, min(gy0 - int(round(36 * scale)), sh - phys_h - 48))
    except Exception:
        pass

    # pywebview expects logical DIPs on Windows when DPI-scaled; convert back cleanly.
    logical_w = max(340, int(round(phys_w / scale)))
    logical_h = max(560, int(round(phys_h / scale)))
    logical_x = max(0, int(round(x / scale)))
    logical_y = max(0, int(round(y / scale)))
    return logical_x, logical_y, logical_w, logical_h


class _WindowController:
    def __init__(self, initial_on_top: bool = True):
        self._on_top = bool(initial_on_top)
        self._setter: Any = None

    def bind(self, setter: Any) -> None:
        self._setter = setter

    def get_on_top(self) -> bool:
        return self._on_top

    def set_on_top(self, enabled: bool) -> bool:
        target = bool(enabled)
        if self._setter is not None:
            self._setter(target)
        self._on_top = target
        return self._on_top


def _find_edge_or_chrome() -> str | None:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _win32_set_topmost_by_title(substr: str, on_top: bool) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def _cb(hwnd: int, _lp: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if substr in buf.value:
            user32.SetWindowPos(hwnd, -1 if on_top else -2, 0, 0, 0, 0, 0x0013)
            return False
        return True

    user32.EnumWindows(enum_proc(_cb), 0)


def launch_desktop(
    *,
    width: int = 380,
    height: int = 720,
    on_top: bool = True,
    pack_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    web_dir: str | Path | None = None,
) -> int:
    """Launch the docked slim sidebar desktop program and exit cleanly when closed."""
    controller = _WindowController(initial_on_top=on_top)
    server, ctx = create_server(
        host="127.0.0.1",
        port=0,
        pack_dir=pack_dir,
        data_dir=data_dir,
        web_dir=web_dir,
    )
    ctx.desktop_mode = True
    ctx.window_controller = controller
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    server_thread = threading.Thread(target=server.serve_forever, name="open-bp-local-api", daemon=True)
    server_thread.start()

    x, y, w, h = compute_initial_geometry(width=width, height=height)

    try:
        try:
            import webview  # type: ignore[import-not-found]
        except ImportError:
            webview = None

        if webview is not None:
            win = webview.create_window(
                APP_TITLE,
                url=url,
                width=w,
                height=h,
                x=x,
                y=y,
                min_size=(330, 500),
                background_color="#0c131d",
                on_top=on_top,
            )

            def _toggle(flag: bool) -> None:
                win.on_top = bool(flag)

            controller.bind(_toggle)
            gui_backend = "edgechromium" if sys.platform == "win32" else None
            webview.start(gui=gui_backend, debug=False)
            return 0

        exe = _find_edge_or_chrome()
        if not exe:
            raise RuntimeError("未找到 pywebview 或 Edge/Chrome，请安装 pywebview: pip install pywebview")
        profile_dir = tempfile.mkdtemp(prefix="open_bp_app_")
        try:
            proc = subprocess.Popen(
                [
                    exe,
                    f"--app={url}",
                    f"--user-data-dir={profile_dir}",
                    f"--window-size={w},{h}",
                    f"--window-position={x},{y}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ]
            )
            controller.bind(lambda flag: _win32_set_topmost_by_title("Open BP", flag))
            if on_top:
                time.sleep(1.2)
                _win32_set_topmost_by_title("Open BP", True)
            proc.wait()
            return 0
        finally:
            shutil.rmtree(profile_dir, ignore_errors=True)
    finally:
        server.shutdown()
        server.server_close()
