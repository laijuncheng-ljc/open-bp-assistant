"""Local-only HTTP server for the open-source BP Assistant Web UI and REST API."""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .knowledge import KnowledgePack, load_knowledge_pack
from .llm_calibrator import (
    analyze_post_match,
    comment_on_top3,
    compile_feedback_to_patch,
    generate_checkup_questions,
    sanitize_patch,
)
from .mock_drill import build_deterministic_drill_patch, generate_drills
from .profile import ProfileStore, TIER_LABELS, UserProfile, suggest_default_variants_for_hero
from .rules import BP_RULES
from .solver import solve, solve_dual_modes
from .vision import (
    VISION_AVAILABLE,
    RoiLayout,
    TemplateLibrary,
    capture_screen_png,
    capture_window_png,
    decode_base64_image,
    list_capture_windows,
    recognize_image,
    render_annotated_preview_b64,
)


def default_web_dir() -> Path:
    import sys

    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "web")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "web")
    here = Path(__file__).resolve()
    candidates.extend([here.parents[2] / "web", Path.cwd() / "web", Path.cwd() / "open_bp_assistant" / "web"])
    for path in candidates:
        if (path / "index.html").is_file():
            return path
    return here.parents[2] / "web"


def default_portraits_dir(pack_dir: Path | None = None) -> Path:
    import sys

    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "portraits")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "assets" / "portraits")
    if pack_dir is not None:
        candidates.append(Path(pack_dir).resolve().parent / "assets" / "portraits")
    here = Path(__file__).resolve()
    candidates.extend(
        [
            here.parents[2] / "assets" / "portraits",
            Path.cwd() / "assets" / "portraits",
            Path.cwd() / "open_bp_assistant" / "assets" / "portraits",
        ]
    )
    for path in candidates:
        if path.is_dir():
            return path
    return here.parents[2] / "assets" / "portraits"


def _persistent_user_data_dir() -> Path:
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return (Path(local_app) / "OpenBPAssistant" / "user_data").resolve()
        return (Path.home() / "AppData" / "Local" / "OpenBPAssistant" / "user_data").resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return (Path(xdg) / "OpenBPAssistant" / "user_data").resolve()
    return (Path.home() / ".local" / "share" / "OpenBPAssistant" / "user_data").resolve()


def _copy_if_missing(src: Path, dst: Path) -> bool:
    if not src.is_file() or dst.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def _merge_dir_if_missing(src_dir: Path, dst_dir: Path) -> int:
    if not src_dir.is_dir():
        return 0
    copied = 0
    for item in sorted(src_dir.iterdir()):
        if item.is_file():
            if _copy_if_missing(item, dst_dir / item.name):
                copied += 1
    return copied


def _migrate_legacy_user_data(target_dir: Path, legacy_dirs: list[Path]) -> list[str]:
    """Non-destructively migrate profile, calibration, snapshots, and custom skin templates.

    Guarantees existing v1.1.x users keep all box/gear/skin settings when upgrading to a new
    one-click release ZIP, and never overwrites newer files already present in `target_dir`.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    migrated_sources: list[str] = []
    seen: set[Path] = set()
    for raw_legacy in legacy_dirs:
        legacy = raw_legacy.resolve()
        if legacy == target_dir or legacy in seen or not legacy.is_dir():
            continue
        seen.add(legacy)
        changed = False
        for fname in ("user_profile.json", "cv_layout.json", "llm_credentials.json"):
            if _copy_if_missing(legacy / fname, target_dir / fname):
                changed = True
        if _merge_dir_if_missing(legacy / "cv_templates", target_dir / "cv_templates") > 0:
            changed = True
        if _merge_dir_if_missing(legacy / "snapshots", target_dir / "snapshots") > 0:
            changed = True
        if changed:
            migrated_sources.append(str(legacy))
    if migrated_sources:
        marker = target_dir / "migrated_from.json"
        if not marker.exists():
            try:
                marker.write_text(
                    json.dumps({"migrated_from": migrated_sources, "ts": time.time()}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
    return migrated_sources


def resolve_default_data_dir(
    pack_dir: Path,
    *,
    explicit_data_dir: str | Path | None = None,
    frozen: bool | None = None,
    executable_path: str | Path | None = None,
) -> Path:
    """Resolve user config directory so future portable releases preserve all user settings."""
    if explicit_data_dir:
        return Path(explicit_data_dir).resolve()
    env_dir = (os.environ.get("OPEN_BP_USER_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if is_frozen:
        exe_dir = Path(executable_path or sys.executable).resolve().parent
        # Optional USB/portable opt-in: place a `portable.flag` file beside OpenBPAssistant.exe.
        if (exe_dir / "portable.flag").is_file():
            return (exe_dir / "user_data").resolve()
        target = _persistent_user_data_dir()
        legacy_dirs = [exe_dir / "user_data"]
        if exe_dir.name != "OpenBPAssistant":
            legacy_dirs.append(exe_dir.parent / "OpenBPAssistant" / "user_data")
        _migrate_legacy_user_data(target, legacy_dirs)
        return target
    return (pack_dir.parent / "user_data").resolve()


class AppContext:
    def __init__(
        self,
        *,
        pack_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
        web_dir: str | Path | None = None,
        verify_pack: bool = True,
    ):
        self.pack: KnowledgePack = load_knowledge_pack(pack_dir, verify_hashes=verify_pack)
        self.data_dir = resolve_default_data_dir(self.pack.pack_dir, explicit_data_dir=data_dir)
        self.web_dir = Path(web_dir).resolve() if web_dir else default_web_dir().resolve()
        self.store = ProfileStore(self.data_dir, self.pack)
        self.layout_path = self.data_dir / "cv_layout.json"
        self.templates = TemplateLibrary(
            self.data_dir / "cv_templates",
            builtin_dir=default_portraits_dir(self.pack.pack_dir),
            skin_bank_path=self.pack.pack_dir / "skin_templates.dat",
        )
        self.lock = threading.Lock()
        self.ui_ready = threading.Event()
        self.last_client_seen: float = time.monotonic()
        self.client_bye_at: float | None = None
        self._drills_cache: dict[str, dict[str, Any]] = {}
        self.desktop_mode: bool = False
        self.window_controller: Any = None


def make_handler(ctx: AppContext):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 20 * 1024 * 1024:
                raise ValueError("请求体过大（上限 20MB）")
            if length <= 0:
                return {}
            body = self.rfile.read(length)
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON 请求体必须是对象")
            return data

        def _serve_static(self, rel_path: str) -> None:
            rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
            target = (ctx.web_dir / rel).resolve()
            if not target.is_relative_to(ctx.web_dir) or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "未找到页面资源"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            if target.suffix == ".js":
                mime = "application/javascript; charset=utf-8"
            elif target.suffix in (".html", ".css"):
                mime = f"{mime}; charset=utf-8"
            raw = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            ctx.last_client_seen = time.monotonic()
            ctx.client_bye_at = None
            try:
                if path == "/api/ping":
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return

                if path == "/api/health":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "service": "open-bp-assistant",
                            "pack": ctx.pack.public_metadata(),
                            "data_dir": str(ctx.data_dir),
                            "vision_available": VISION_AVAILABLE,
                            "template_count": len(ctx.templates.list_hero_ids()),
                            "skin_template_count": ctx.templates.skin_template_count,
                        },
                    )
                    return

                if path == "/api/bootstrap":
                    ctx.ui_ready.set()
                    with ctx.lock:
                        profile = ctx.store.load()
                        layout = RoiLayout.load(ctx.layout_path)
                        snaps = ctx.store.list_snapshots()
                        w_heroes = ctx.pack.active_weight_heroes()
                        ladder_heroes = ctx.pack.active_ladder_heroes()
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "pack": ctx.pack.public_metadata(),
                                "catalog": ctx.pack.catalog,
                                "weight_heroes": w_heroes,
                                "ladder_heroes": ladder_heroes,
                                "tag_labels": ctx.pack.tag_labels,
                                "variants": ctx.pack.variants,
                                "hero_profiles": {str(k): v for k, v in ctx.pack.hero_profiles.items()},
                                "presets": ctx.pack.presets,
                                "skeletons": ctx.pack.skeletons,
                                "tier_labels": TIER_LABELS,
                                "rules": [r.as_dict() for r in BP_RULES],
                                "profile": profile.as_dict(redact_key=True),
                                "snapshots": snaps,
                                "vision": {
                                    "available": VISION_AVAILABLE,
                                    "layout": layout.as_dict(),
                                    "templates": ctx.templates.list_hero_ids(),
                                    "skin_template_count": ctx.templates.skin_template_count,
                                },
                                "desktop": {
                                    "enabled": ctx.desktop_mode,
                                    "on_top": ctx.window_controller.get_on_top() if ctx.window_controller else False,
                                    "data_dir": str(ctx.data_dir),
                                },
                            },
                        )
                    return

                if path == "/api/vision/windows":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "vision_available": VISION_AVAILABLE, "windows": list_capture_windows()},
                    )
                    return

                if path.startswith("/api/vision/template/") and path.endswith(".png"):
                    stem = path[len("/api/vision/template/") : -4]
                    if stem.isdigit():
                        tpl_file = ctx.templates.resolve_portrait_path(int(stem))
                        if tpl_file is not None and tpl_file.is_file():
                            raw = tpl_file.read_bytes()
                            self.send_response(HTTPStatus.OK)
                            self.send_header("Content-Type", "image/png")
                            self.send_header("Content-Length", str(len(raw)))
                            self.send_header("Cache-Control", "no-store")
                            self.end_headers()
                            self.wfile.write(raw)
                            return
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "未校准该英雄模板"})
                    return

                if path == "/api/profile/export":
                    with ctx.lock:
                        profile = ctx.store.load()
                        payload = json.dumps(
                            profile.export_portable_dict(ctx.pack),
                            ensure_ascii=False,
                            indent=2,
                        ).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Disposition", 'attachment; filename="open-bp-box-config.json"')
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if path == "/api/drills":
                    with ctx.lock:
                        profile = ctx.store.load()
                        drills = generate_drills(ctx.pack, profile)
                        ctx._drills_cache = {d["id"]: d for d in drills}
                        self._send_json(HTTPStatus.OK, {"drills": drills})
                    return

                if path.startswith("/api/"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知接口: {path}"})
                    return

                self._serve_static(path)
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/desktop/bye":
                    length = int(self.headers.get("Content-Length") or 0)
                    if length > 0:
                        self.rfile.read(min(length, 4096))
                    ctx.client_bye_at = time.monotonic()
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return

                ctx.last_client_seen = time.monotonic()
                ctx.client_bye_at = None
                body = self._read_json()

                if path == "/api/profile":
                    with ctx.lock:
                        incoming = dict(body.get("profile") or body)
                        inc_llm = incoming.get("llm_settings")
                        clear_creds = bool(isinstance(inc_llm, dict) and inc_llm.get("clear_api_key"))
                        updated = UserProfile.from_dict(incoming, ctx.pack)
                        snap_id = ctx.store.save(
                            updated,
                            snapshot_reason=str(body.get("reason") or "manual"),
                            clear_credentials=clear_creds,
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "snapshot_id": snap_id,
                                "profile": updated.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/profile/patch":
                    with ctx.lock:
                        profile = ctx.store.load()
                        patch, _ = sanitize_patch(body.get("patch") or {}, profile, ctx.pack)
                        diff = profile.apply_patch(patch, ctx.pack)
                        snap_id = ctx.store.save(profile, snapshot_reason="patch") if diff else None
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "snapshot_id": snap_id,
                                "diff": diff,
                                "profile": profile.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/profile/import":
                    with ctx.lock:
                        current = ctx.store.load()
                        raw_import = body.get("data") if isinstance(body, dict) and "data" in body else body
                        if isinstance(raw_import, str):
                            raw_import = json.loads(raw_import)
                        updated = UserProfile.from_portable_import(
                            raw_import,
                            ctx.pack,
                            current_llm_settings=current.llm_settings,
                        )
                        snap_id = ctx.store.save(updated, snapshot_reason="import")
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "snapshot_id": snap_id,
                                "profile": updated.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/profile/auto-gear":
                    overwrite = bool(body.get("overwrite", False))
                    with ctx.lock:
                        profile = ctx.store.load()
                        filled = 0
                        for hid in profile.own_box:
                            cfg = profile.hero_config(hid)
                            if overwrite or not cfg.variants:
                                suggested = suggest_default_variants_for_hero(hid, ctx.pack)
                                if suggested and suggested != cfg.variants:
                                    cfg.variants = suggested
                                    profile.heroes[str(int(hid))] = cfg
                                    filled += 1
                        snap_id = ctx.store.save(profile, snapshot_reason="auto_gear") if filled else None
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "filled_count": filled,
                                "snapshot_id": snap_id,
                                "profile": profile.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/profile/rollback":
                    snap_id = str(body.get("snapshot_id") or "")
                    with ctx.lock:
                        restored = ctx.store.rollback(snap_id)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "profile": restored.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/window/ontop":
                    if not ctx.desktop_mode or ctx.window_controller is None:
                        self._send_json(HTTPStatus.OK, {"ok": False, "desktop": False, "on_top": False})
                        return
                    state_flag = ctx.window_controller.set_on_top(bool(body.get("on_top", False)))
                    self._send_json(HTTPStatus.OK, {"ok": True, "desktop": True, "on_top": state_flag})
                    return

                if path == "/api/solve":
                    with ctx.lock:
                        profile = ctx.store.load()
                    bp_state = body.get("state") or body
                    result = solve_dual_modes(bp_state, ctx.pack, profile)
                    self._send_json(HTTPStatus.OK, {"ok": True, "result": result})
                    return

                if path == "/api/drills/apply":
                    with ctx.lock:
                        profile = ctx.store.load()
                        drill_id = str(body.get("drill_id") or "")
                        drill = ctx._drills_cache.get(drill_id)
                        if not drill:
                            drills = generate_drills(ctx.pack, profile)
                            ctx._drills_cache = {d["id"]: d for d in drills}
                            drill = ctx._drills_cache.get(drill_id)
                        if not drill:
                            raise ValueError(f"未找到考题: {drill_id}")
                        if body.get("agree"):
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "ok": True,
                                    "diff": ["已记录认同当前推荐，配置保持不变。"],
                                    "profile": profile.as_dict(redact_key=True),
                                    "snapshots": ctx.store.list_snapshots(),
                                },
                            )
                            return
                        note = str(body.get("note") or "")
                        if body.get("use_llm") and profile.llm_enabled():
                            res = compile_feedback_to_patch(note or "根据我的模拟选择微调策略", profile, ctx.pack, context=drill)
                            patch = res.get("patch") or {}
                        else:
                            chosen = body.get("chosen_hero_id")
                            chosen_id = int(chosen) if chosen is not None and str(chosen).isdigit() else None
                            patch, _ = build_deterministic_drill_patch(
                                drill, chosen_id, str(body.get("action_kind") or "rule"), note, ctx.pack
                            )
                        diff = profile.apply_patch(patch, ctx.pack)
                        snap_id = ctx.store.save(profile, snapshot_reason="drill") if diff else None
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "ok": True,
                                "snapshot_id": snap_id,
                                "diff": diff or ["未产生配置变更"],
                                "profile": profile.as_dict(redact_key=True),
                                "snapshots": ctx.store.list_snapshots(),
                            },
                        )
                    return

                if path == "/api/vision/layout":
                    layout = RoiLayout.from_dict(body.get("layout") or body)
                    layout.save(ctx.layout_path)
                    self._send_json(HTTPStatus.OK, {"ok": True, "layout": layout.as_dict()})
                    return

                if path == "/api/vision/recognize":
                    if not VISION_AVAILABLE:
                        self._send_json(HTTPStatus.OK, {"ok": False, "vision_available": False, "error": "未安装 pillow/numpy，无法识图。"})
                        return
                    captured_window = None
                    if body.get("capture_window"):
                        hwnd_val = body.get("hwnd")
                        hwnd_int = int(hwnd_val) if hwnd_val is not None and str(hwnd_val).isdigit() else None
                        img_bytes, captured_window = capture_window_png(hwnd=hwnd_int)
                    elif body.get("capture_screen"):
                        img_bytes = capture_screen_png()
                    elif body.get("image_base64"):
                        img_bytes = decode_base64_image(str(body["image_base64"]))
                    else:
                        raise ValueError("请提供 image_base64、capture_window=true 或 capture_screen=true")
                    layout = RoiLayout.load(ctx.layout_path)
                    threshold = float(body.get("threshold", 0.35))
                    with ctx.lock:
                        own_box_ids = list(ctx.store.load().own_box)
                    res = recognize_image(
                        img_bytes,
                        layout,
                        ctx.templates,
                        threshold=threshold,
                        preferred_hero_ids=ctx.pack.active_weight_heroes(),
                        own_box_hero_ids=own_box_ids,
                        map_signatures=ctx.pack.catalog.get("map_signatures"),
                        map_names=ctx.pack.catalog.get("maps"),
                    )
                    extra: dict[str, Any] = {}
                    if captured_window is not None:
                        extra["window"] = captured_window
                    if body.get("include_preview", True):
                        import base64 as _b64

                        extra["preview_base64"] = render_annotated_preview_b64(
                            img_bytes,
                            layout,
                            res,
                            hero_names=ctx.pack.catalog.get("heroes"),
                        )
                        extra["raw_base64"] = "data:image/png;base64," + _b64.b64encode(img_bytes).decode("ascii")
                    self._send_json(HTTPStatus.OK, {"ok": True, **res, **extra})
                    return

                if path == "/api/vision/calibrate":
                    if not VISION_AVAILABLE:
                        self._send_json(HTTPStatus.OK, {"ok": False, "vision_available": False, "error": "未安装 pillow/numpy"})
                        return
                    img_bytes = decode_base64_image(str(body.get("image_base64") or ""))
                    side = int(body["side"])
                    slot_idx = int(body["slot"])
                    hero_id = int(body["hero_id"])
                    layout = RoiLayout.load(ctx.layout_path)
                    ctx.templates.calibrate_slot(img_bytes, layout, side, slot_idx, hero_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "hero_id": hero_id,
                            "name": ctx.pack.hero_name(hero_id),
                            "templates": ctx.templates.list_hero_ids(),
                        },
                    )
                    return

                if path == "/api/llm/checkup":
                    with ctx.lock:
                        profile = ctx.store.load()
                    res = generate_checkup_questions(profile, ctx.pack)
                    self._send_json(HTTPStatus.OK, {"ok": True, **res})
                    return

                if path == "/api/llm/compile":
                    with ctx.lock:
                        profile = ctx.store.load()
                    text = str(body.get("text") or "").strip()
                    if not text:
                        raise ValueError("请输入校准需求描述")
                    res = compile_feedback_to_patch(text, profile, ctx.pack, context=body.get("context"))
                    self._send_json(HTTPStatus.OK, {"ok": True, **res})
                    return

                if path == "/api/llm/postmatch":
                    with ctx.lock:
                        profile = ctx.store.load()
                    steps = body.get("steps") or []
                    won = bool(body.get("won", False))
                    note = str(body.get("note") or "").strip()
                    if not note:
                        raise ValueError("请填写一句赛后复盘备注")
                    res = analyze_post_match(steps, won, note, profile, ctx.pack)
                    self._send_json(HTTPStatus.OK, {"ok": True, **res})
                    return

                if path == "/api/llm/comment":
                    with ctx.lock:
                        profile = ctx.store.load()
                    bp_state = body.get("state") or {}
                    solve_res = body.get("result") or {}
                    res = comment_on_top3(bp_state, solve_res, profile, ctx.pack)
                    self._send_json(HTTPStatus.OK, {"ok": True, **res})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知接口: {path}"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    return Handler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8790,
    *,
    pack_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    web_dir: str | Path | None = None,
) -> tuple[ThreadingHTTPServer, AppContext]:
    ctx = AppContext(pack_dir=pack_dir, data_dir=data_dir, web_dir=web_dir)
    server = ThreadingHTTPServer((host, port), make_handler(ctx))
    return server, ctx


def run_server(host: str = "127.0.0.1", port: int = 8790) -> None:
    server, ctx = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    print(f"Open BP Assistant listening on http://{host}:{actual_port}")
    print(f"Knowledge pack: {ctx.pack.manifest.get('pack_id')} ({ctx.pack.manifest.get('version')})")
    print(f"Vision available: {VISION_AVAILABLE} | User data: {ctx.data_dir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
