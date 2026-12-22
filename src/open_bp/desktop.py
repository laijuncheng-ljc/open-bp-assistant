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


def _win32_find_window_by_title(target_title: str) -> int | None:
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    exact: int | None = None
    prefix: int | None = None

    def _cb(hwnd: int, _lp: int) -> bool:
        nonlocal exact, prefix
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        if title == target_title:
            exact = int(hwnd)
            return False
        if prefix is None and title.startswith(target_title):
            prefix = int(hwnd)
        return True

    user32.EnumWindows(enum_proc(_cb), 0)
    return exact if exact is not None else prefix


def _win32_set_topmost_by_title(target_title: str, on_top: bool) -> bool:
    if sys.platform != "win32":
        return False
    hwnd = _win32_find_window_by_title(target_title)
    if hwnd is None:
        return False
    ctypes.windll.user32.SetWindowPos(hwnd, -1 if on_top else -2, 0, 0, 0, 0, 0x0013)
    return True


def _edge_app_args(exe: str, url: str, profile_dir: str, x: int, y: int, w: int, h: int) -> list[str]:
    return [
        exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        f"--window-size={w},{h}",
        f"--window-position={x},{y}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--proxy-bypass-list=127.0.0.1;localhost",
        "--disable-features=msEdgeStartupBoost",
    ]


def _setup_desktop_logger(data_dir: Path) -> list[tuple[Any, Any]]:
    import logging

    attached: list[tuple[Any, Any]] = []
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        log_path = data_dir / "desktop.log"
        fmt = logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s")
        for name in ("open_bp.desktop", "pywebview"):
            lg = logging.getLogger(name)
            lg.setLevel(logging.INFO)
            if not any(isinstance(h, logging.FileHandler) and Path(h.baseFilename) == log_path for h in lg.handlers):
                fh = logging.FileHandler(log_path, encoding="utf-8")
                fh.setFormatter(fmt)
                lg.addHandler(fh)
                attached.append((lg, fh))
    except Exception:
        pass
    return attached


def _teardown_desktop_logger(attached: list[tuple[Any, Any]]) -> None:
    for lg, fh in attached:
        try:
            lg.removeHandler(fh)
            fh.close()
        except Exception:
            pass


def _launch_edge_app_or_browser(
    url: str,
    x: int,
    y: int,
    w: int,
    h: int,
    on_top: bool,
    controller: _WindowController,
    ctx: Any,
) -> int:
    import logging
    import webbrowser

    logger = logging.getLogger("open_bp.desktop")
    exe = _find_edge_or_chrome()
    if not exe:
        logger.warning("Neither Edge nor Chrome found; opening default browser at %s", url)
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            return 0

    profile_dir = tempfile.mkdtemp(prefix="open_bp_app_")
    try:
        args = _edge_app_args(exe, url, profile_dir, x, y, w, h)
        logger.info("Launching native app sidebar: %s", args)
        proc = subprocess.Popen(args)
        controller.bind(lambda flag: _win32_set_topmost_by_title(APP_TITLE, flag))

        if on_top:
            def _pin_when_ready() -> None:
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline:
                    if _win32_set_topmost_by_title(APP_TITLE, True):
                        return
                    time.sleep(0.25)

            threading.Thread(target=_pin_when_ready, name="open-bp-topmost", daemon=True).start()

        proc.wait()
        # Edge/Chrome may exit the launcher process immediately when handing off to an existing instance
        # or restarting its renderer. Keep the local backend alive via F5-safe frontend heartbeat!
        wait_deadline = time.monotonic() + 15.0
        while not ctx.ui_ready.is_set() and time.monotonic() < wait_deadline:
            bye_at = getattr(ctx, "client_bye_at", None)
            if bye_at is not None and (time.monotonic() - bye_at) >= 2.5:
                return 0
            time.sleep(0.2)
        if ctx.ui_ready.is_set():
            logger.info("Keeping backend alive via frontend heartbeat (url=%s)", url)
            while True:
                now = time.monotonic()
                bye_at = getattr(ctx, "client_bye_at", None)
                if bye_at is not None and (now - bye_at) >= 2.5:
                    logger.info("Client closed gracefully (bye received); shutting down.")
                    break
                if (now - float(getattr(ctx, "last_client_seen", now))) >= 15.0:
                    logger.info("Client heartbeat timed out (15s); shutting down.")
                    break
                time.sleep(0.5)
        return 0
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


def launch_desktop(
    *,
    width: int = 380,
    height: int = 720,
    on_top: bool = True,
    pack_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    web_dir: str | Path | None = None,
    use_pywebview: bool = False,
) -> int:
    """Launch the docked slim sidebar desktop program and exit cleanly when closed."""
    import logging
    import os

    logger = logging.getLogger("open_bp.desktop")
    controller = _WindowController(initial_on_top=on_top)
    server, ctx = create_server(
        host="127.0.0.1",
        port=0,
        pack_dir=pack_dir,
        data_dir=data_dir,
        web_dir=web_dir,
    )
    log_handles = _setup_desktop_logger(ctx.data_dir)
    ctx.desktop_mode = True
    ctx.window_controller = controller
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    server_thread = threading.Thread(target=server.serve_forever, name="open-bp-local-api", daemon=True)
    server_thread.start()

    x, y, w, h = compute_initial_geometry(width=width, height=height)

    try:
        # On Windows, use native Edge/Chrome --app= sidebar by default: zero .NET/pythonnet/Zone.Identifier
        # DLL errors and zero blank WebView2/mshtml windows.
        if sys.platform == "win32" and not use_pywebview:
            return _launch_edge_app_or_browser(url, x, y, w, h, on_top, controller, ctx)

        os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--proxy-bypass-list=127.0.0.1;localhost")
        try:
            import webview  # type: ignore[import-not-found]
        except Exception as exc:
            logger.warning("pywebview unavailable (%r); falling back to Edge/Chrome app mode", exc)
            webview = None

        if webview is not None:
            can_use_webview = True
            if sys.platform == "win32":
                try:
                    import webview.platforms.winforms as wf  # type: ignore[import-not-found]

                    can_use_webview = bool(getattr(wf, "is_chromium", False))
                    if not can_use_webview:
                        logger.warning("pywebview fell back to mshtml; switching to Edge/Chrome app mode")
                except Exception as exc:
                    logger.warning("pywebview winforms check failed (%r); switching to Edge/Chrome app mode", exc)
                    can_use_webview = False

            if can_use_webview:
                cache_dir = ctx.data_dir / "webview_cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                closed_evt = threading.Event()
                fallback_needed = threading.Event()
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

                def _on_closed() -> None:
                    closed_evt.set()

                win.events.closed += _on_closed

                def _toggle(flag: bool) -> None:
                    win.on_top = bool(flag)

                controller.bind(_toggle)

                def _watchdog() -> None:
                    if not ctx.ui_ready.wait(timeout=6.0) and not closed_evt.is_set():
                        logger.warning("WebView2 blank screen detected (no /api/bootstrap within 6s); switching to Edge/Chrome app mode")
                        fallback_needed.set()
                        try:
                            win.destroy()
                        except Exception:
                            pass

                threading.Thread(target=_watchdog, name="open-bp-ui-watchdog", daemon=True).start()
                try:
                    gui_backend = "edgechromium" if sys.platform == "win32" else None
                    webview.start(
                        gui=gui_backend,
                        debug=False,
                        private_mode=False,
                        storage_path=str(cache_dir),
                    )
                    if not fallback_needed.is_set():
                        return 0
                except Exception as exc:
                    logger.exception("pywebview failed (%r); falling back to Edge/Chrome app mode", exc)

        return _launch_edge_app_or_browser(url, x, y, w, h, on_top, controller, ctx)
    finally:
        server.shutdown()
        server.server_close()
        _teardown_desktop_logger(log_handles)
