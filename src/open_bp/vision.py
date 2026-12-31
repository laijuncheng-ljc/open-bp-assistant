"""Pure-visual BP state recognition module.

Matches local hero portrait templates stored inside user_data/cv_templates/
against symmetric Peak Arena BP screen landmarks.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import struct
import sys
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageGrab

    VISION_AVAILABLE = True
except ImportError:
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageGrab = None  # type: ignore[assignment]
    VISION_AVAILABLE = False


FEATURE_SIZE = 40

if VISION_AVAILABLE:
    _YY, _XX = np.mgrid[0:FEATURE_SIZE, 0:FEATURE_SIZE]
    _NX = (_XX + 0.5) / FEATURE_SIZE
    _NY = (_YY + 0.5) / FEATURE_SIZE
    _DIST = np.sqrt((_NX - 0.5) ** 2 + (_NY - 0.5) ** 2)
    _BL_HOLE_DIST = np.sqrt((_NX - 0.20) ** 2 + (_NY - 0.80) ** 2)
    # Mask inner portrait face: excludes top faction badges (ny < 0.28), outer circular border,
    # bottom-left class-icon black hole ((nx-0.20)^2 + (ny-0.80)^2 <= 0.235^2), and bottom-right Lv70 text.
    _FACE_MASK = (
        (_DIST <= 0.42)
        & (_NY >= 0.28)
        & (_BL_HOLE_DIST > 0.235)
        & ~((_NX > 0.62) & (_NY > 0.65))
    )
else:
    _FACE_MASK = None


def default_grid_boxes(x0: float, y0: float, x1: float, y1: float, rows: int = 5, cols: int = 3) -> list[list[float]]:
    """Generate normalized [x0, y0, x1, y1] slot ROIs for a rows x cols roster panel."""
    boxes: list[list[float]] = []
    cell_w = (x1 - x0) / cols
    cell_h = (y1 - y0) / rows
    pad_x = cell_w * 0.05
    pad_y = cell_h * 0.05
    for r in range(rows):
        for c in range(cols):
            boxes.append(
                [
                    round(x0 + c * cell_w + pad_x, 4),
                    round(y0 + r * cell_h + pad_y, 4),
                    round(x0 + (c + 1) * cell_w - pad_x, 4),
                    round(y0 + (r + 1) * cell_h - pad_y, 4),
                ]
            )
    return boxes


def _centered_5x3_boxes(
    cx_start: float,
    dx_col: float,
    cy_start: float,
    dy_row: float,
    rx: float,
    ry: float,
) -> list[list[float]]:
    boxes: list[list[float]] = []
    for r in range(5):
        cy = cy_start + r * dy_row
        for c in range(3):
            cx = cx_start + c * dx_col
            boxes.append(
                [
                    round(max(0.0, cx - rx), 4),
                    round(max(0.0, cy - ry), 4),
                    round(min(1.0, cx + rx), 4),
                    round(min(1.0, cy + ry), 4),
                ]
            )
    return boxes


def peak_bp_boxes(side: int, *, active: bool) -> list[list[float]]:
    """Calibrated 5x3 circular portrait slots for Peak Arena BP scrolls.

    In Peak Arena BP, the currently targeted parchment scroll slightly zooms in (~8%),
    while the inactive side is slightly smaller (dy_row=0.0855) and dimmed.
    """
    if side == 0:
        if active:
            return _centered_5x3_boxes(0.0555, 0.0757, 0.386, 0.094, 0.0348, 0.0445)
        return _centered_5x3_boxes(0.056, 0.0705, 0.394, 0.0855, 0.0308, 0.0393)
    if active:
        return _centered_5x3_boxes(0.793, 0.0757, 0.386, 0.094, 0.0348, 0.0445)
    return _centered_5x3_boxes(0.803, 0.0705, 0.394, 0.0855, 0.0308, 0.0393)


@dataclass(slots=True)
class RoiLayout:
    name: str = "peak_bp_5x3"
    side_0: list[list[float]] = field(default_factory=lambda: peak_bp_boxes(0, active=False))
    side_1: list[list[float]] = field(default_factory=lambda: peak_bp_boxes(1, active=True))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "RoiLayout":
        if not isinstance(raw, dict):
            return cls()

        def _clean(items):
            out = []
            for box in items or []:
                if isinstance(box, (list, tuple)) and len(box) == 4:
                    vals = [max(0.0, min(1.0, float(v))) for v in box]
                    if vals[2] > vals[0] and vals[3] > vals[1]:
                        out.append(vals)
            return out

        s0 = _clean(raw.get("side_0"))
        s1 = _clean(raw.get("side_1"))
        return cls(
            name=str(raw.get("name") or "custom")[:48],
            side_0=s0 if len(s0) == 15 else peak_bp_boxes(0, active=False),
            side_1=s1 if len(s1) == 15 else peak_bp_boxes(1, active=True),
        )

    @classmethod
    def load(cls, path: Path) -> "RoiLayout":
        if not path.is_file():
            return cls()
        try:
            return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.as_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _crop_normalized(img, box: list[float], dx: float = 0.0, dy: float = 0.0):
    w, h = img.size
    x0 = max(0, min(w - 1, int((box[0] + dx) * w)))
    y0 = max(0, min(h - 1, int((box[1] + dy) * h)))
    x1 = max(x0 + 1, min(w, int((box[2] + dx) * w)))
    y1 = max(y0 + 1, min(h, int((box[3] + dy) * h)))
    return img.crop((x0, y0, x1, y1))


def _feature_vector(crop):
    """Compute dimming-invariant z-scored inner-face RGB + opponent-color + multi-scale gradient embedding."""
    rgb = crop.convert("RGB").resize((FEATURE_SIZE, FEATURE_SIZE), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    m = _FACE_MASK
    c = arr[m]
    if float(c.std()) <= 1e-4:
        vec = c.reshape(-1).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-6 else vec

    c_norm = (c - c.mean(axis=0, keepdims=True)) / np.maximum(c.std(axis=0, keepdims=True), 0.04)
    rg = (arr[..., 0] - arr[..., 1])[m]
    yb = (0.5 * (arr[..., 0] + arr[..., 1]) - arr[..., 2])[m]
    rg = (rg - float(rg.mean())) / max(float(rg.std()), 0.03)
    yb = (yb - float(yb.mean())) / max(float(yb.std()), 0.03)

    gray = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
    gx1 = np.diff(gray, axis=1, prepend=gray[:, :1])[m]
    gy1 = np.diff(gray, axis=0, prepend=gray[:1, :])[m]
    gx2 = (gray - np.roll(gray, 2, axis=1))[m]
    gy2 = (gray - np.roll(gray, 2, axis=0))[m]
    g_vec = np.concatenate([gx1, gy1, gx2 * 0.7, gy2 * 0.7])
    g_vec = (g_vec - float(g_vec.mean())) / max(float(g_vec.std()), 0.03)

    vec = np.concatenate([c_norm.reshape(-1) * 0.9, rg * 0.8, yb * 0.8, g_vec * 1.1]).astype(np.float32)
    vec = vec - float(np.mean(vec))
    norm = float(np.linalg.norm(vec))
    if norm > 1e-6:
        vec = vec / norm
    return vec


def _slot_status(crop) -> dict[str, Any]:
    """Heuristic status detector based on saturation, luminance, and red ban stamp."""
    rgb = crop.convert("RGB").resize((24, 24))
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    vmax = np.max(arr, axis=2)
    vmin = np.min(arr, axis=2)
    sat = np.where(vmax > 1e-4, (vmax - vmin) / np.maximum(vmax, 1e-4), 0.0)
    mean_lum = float(np.mean(0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]))
    mean_sat = float(np.mean(sat))
    # Use inner circle region (excluding white parchment corners) so bright-side
    # red "禁用" stamps are detected just as cleanly as dimmed-side ones.
    # Exclude pure-black off-screen padding pixels (when game window partially extends past monitor edge x < 0).
    inner = arr[5:19, 5:19]
    vis_inner = inner[inner.max(axis=2) > 0.025]
    if vis_inner.size == 0:
        vis_inner = inner.reshape(-1, 3)
    center_lum = float(np.mean(0.299 * vis_inner[:, 0] + 0.587 * vis_inner[:, 1] + 0.114 * vis_inner[:, 2]))
    band = arr[8:17, 4:20]
    vis_band = band[band.max(axis=2) > 0.025]
    if vis_band.size == 0:
        vis_band = band.reshape(-1, 3)
    red_bar = float(((vis_band[:, 0] > 0.16) & (vis_band[:, 1] < 0.11) & (vis_band[:, 2] < 0.11)).mean())
    bright_red_bar = float(((vis_band[:, 0] > 0.35) & (vis_band[:, 1] < 0.14) & (vis_band[:, 2] < 0.14)).mean())
    blue_bar = float(((vis_band[:, 2] > 0.18) & ((vis_band[:, 2] - vis_band[:, 0]) > 0.08) & (center_lum < 0.38)).mean())
    red_bias = float(np.mean(vis_band[:, 0] - 0.5 * (vis_band[:, 1] + vis_band[:, 2])))
    if (red_bar >= 0.14 and center_lum < 0.34) or (bright_red_bar >= 0.18 and center_lum < 0.36) or (red_bias > 0.20 and center_lum < 0.32):
        status = "banned"
    elif blue_bar >= 0.14:
        status = "picked"
    elif mean_sat < 0.11 and center_lum < 0.26:
        status = "banned"
    elif center_lum < 0.14:
        status = "picked_or_dim"
    else:
        status = "available"
    return {
        "status": status,
        "brightness": round(mean_lum, 3),
        "saturation": round(mean_sat, 3),
    }


def _decode_image_bytes(image_bytes: bytes):
    if not VISION_AVAILABLE:
        raise RuntimeError("视觉识别依赖 pillow 和 numpy，请先安装: pip install pillow numpy")
    return Image.open(io.BytesIO(image_bytes)).convert("RGB")


def decode_base64_image(data_url_or_b64: str) -> bytes:
    text = (data_url_or_b64 or "").strip()
    if "," in text and text.startswith("data:"):
        text = text.split(",", 1)[1]
    return base64.b64decode(text)


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_IGNORED_WINDOW_TITLES = {
    "Program Manager",
    "Windows 输入体验",
    "Windows Input Experience",
    "Microsoft Text Input Application",
    "NVIDIA GeForce Overlay",
}


def list_capture_windows() -> list[dict[str, Any]]:
    """List visible top-level windows on Windows."""
    if sys.platform != "win32":
        return []
    _enable_dpi_awareness()
    user32 = ctypes.windll.user32
    windows: list[dict[str, Any]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title in _IGNORED_WINDOW_TITLES:
            return True
        is_game = any(k in title for k in ("梦幻模拟战", "Langrisser"))
        minimized = bool(user32.IsIconic(hwnd))
        if minimized:
            if is_game:
                windows.append(
                    {"hwnd": int(hwnd), "title": title, "size": [0, 0], "box": [0, 0, 0, 0], "is_game": True, "minimized": True}
                )
            return True
        crect = wt.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
            return True
        cw = int(crect.right - crect.left)
        ch = int(crect.bottom - crect.top)
        if cw < 300 or ch < 200:
            return True
        pt = wt.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return True
        box = [int(pt.x), int(pt.y), int(pt.x + cw), int(pt.y + ch)]
        windows.append({"hwnd": int(hwnd), "title": title, "size": [cw, ch], "box": box, "is_game": is_game, "minimized": False})
        return True

    user32.EnumWindows(enum_proc(_callback), 0)
    windows.sort(key=lambda item: (0 if item["is_game"] else 1, 1 if item["minimized"] else 0, item["box"][1], item["box"][0]))
    return windows


def capture_screen_png(bbox: tuple[int, int, int, int] | None = None) -> bytes:
    if not VISION_AVAILABLE:
        raise RuntimeError("截屏功能依赖 pillow，请先安装: pip install pillow numpy")
    _enable_dpi_awareness()
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def capture_window_png(hwnd: int | None = None) -> tuple[bytes, dict[str, Any]]:
    """Capture the client area of a detected game window (or selected hwnd)."""
    windows = list_capture_windows()
    target = None
    if hwnd is not None:
        target = next((w for w in windows if w["hwnd"] == int(hwnd)), None)
    if target is None:
        target = next((w for w in windows if w["is_game"] and not w.get("minimized")), None)
    if target is None:
        target = next((w for w in windows if w["is_game"]), None)
    if target is None:
        raise RuntimeError("未检测到游戏窗口，请打开或还原游戏窗口后重试。")
    if target.get("minimized"):
        raise RuntimeError(f"游戏窗口「{target['title']}」当前处于最小化状态，请先还原到桌面且不要被遮挡后再点一键截屏。")
    x0, y0, x1, y1 = target["box"]
    return capture_screen_png(bbox=(x0, y0, x1, y1)), target


def render_annotated_preview_b64(
    image_bytes: bytes,
    layout: RoiLayout,
    recognition: dict[str, Any],
    *,
    hero_names: dict[str, str] | None = None,
) -> str:
    """Draw symmetric anchor lines, ROI boxes, and match labels onto the captured frame."""
    img = _decode_image_bytes(image_bytes).copy()
    w, h = img.size
    draw = ImageDraw.Draw(img)
    sym = recognition.get("symmetry_audit") or {}
    if sym.get("ok") and sym.get("x_axis") is not None:
        ax = int(round(float(sym["x_axis"]) * w))
        draw.line([(ax, int(h * 0.01)), (ax, int(h * 0.92))], fill=(71, 224, 210), width=2)
        fw = float(sym.get("frame_w") or 0.075)
        y_top = int(round(float(sym.get("pick_y_top") or 0.32) * h))
        y_bot = int(round(float(sym.get("pick_y_bot") or 0.86) * h))
        for px in (sym.get("pick_x_L"), sym.get("pick_x_R")):
            if px is not None:
                fx0 = int(round((float(px) - fw * 0.5) * w))
                fx1 = int(round((float(px) + fw * 0.5) * w))
                draw.rectangle([fx0, y_top, fx1, y_bot], outline=(255, 215, 110), width=2)

    colors = {"0": (71, 224, 210), "1": (244, 183, 64)}
    eff_layout = recognition.get("effective_layout") or layout.as_dict()
    for side_key in ("0", "1"):
        boxes = eff_layout.get(f"side_{side_key}") or (layout.side_0 if side_key == "0" else layout.side_1)
        slots_info = (recognition.get("sides") or {}).get(side_key) or []
        base_color = colors[side_key]
        for idx, box in enumerate(boxes):
            x0, y0 = int(round(box[0] * w)), int(round(box[1] * h))
            x1, y1 = int(round(box[2] * w)), int(round(box[3] * h))
            info = slots_info[idx] if idx < len(slots_info) else {}
            matched = bool(info.get("matched"))
            status = info.get("status")
            banned = status == "banned"
            picked = status == "picked"
            col = (240, 106, 106) if banned else ((96, 165, 250) if picked else ((92, 214, 141) if matched else base_color))
            draw.rectangle([x0, y0, x1, y1], outline=col, width=2)
            hid = info.get("hero_id")
            tag = f"S{side_key}:{idx}"
            if matched and hid is not None:
                tag += f" #{hid}"
            if banned:
                tag += " BAN"
            elif picked:
                tag += " PICK"
            draw.rectangle([x0, max(0, y0 - 12), min(w, x0 + len(tag) * 6 + 4), y0 + 2], fill=(14, 19, 27))
            draw.text((x0 + 2, max(0, y0 - 11)), tag, fill=col)
    if w > 960:
        img = img.resize((960, int(round(h * 960 / w))))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _hero_id_from_stem(stem: str) -> int | None:
    head = stem.split("_", 1)[0]
    return int(head) if head.isdigit() else None


def load_skin_feature_bank(path: str | Path) -> tuple[list[int], Any]:
    """Load compact zlib-compressed int8 OBS1 built-in SP/skin feature bank."""
    if not VISION_AVAILABLE:
        return [], None
    bank_path = Path(path)
    if not bank_path.is_file():
        return [], None
    raw = zlib.decompress(bank_path.read_bytes())
    if len(raw) < 12 or raw[:4] != b"OBS1":
        raise ValueError(f"Invalid skin feature bank header: {bank_path.name}")
    n_items, feat_dim = struct.unpack_from("<II", raw, 4)
    if n_items == 0 or feat_dim == 0:
        return [], None
    off = 12
    hids_end = off + 4 * n_items
    scales_end = hids_end + 4 * n_items
    q_end = scales_end + n_items * feat_dim
    if q_end != len(raw):
        raise ValueError(f"Skin feature bank length mismatch: {bank_path.name}")
    hids = np.frombuffer(raw, dtype="<u4", count=n_items, offset=off).tolist()
    scales = np.frombuffer(raw, dtype="<f4", count=n_items, offset=hids_end)
    q = np.frombuffer(raw, dtype=np.int8, count=n_items * feat_dim, offset=scales_end).reshape(n_items, feat_dim)
    mat = q.astype(np.float32) * scales[:, None]
    norms = np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-6)
    mat /= norms
    return [int(h) for h in hids], mat


class TemplateLibrary:
    """Built-in hero portraits, precomputed SP/skin feature bank, and user-owned local overrides."""

    def __init__(
        self,
        templates_dir: str | Path,
        *,
        builtin_dir: str | Path | None = None,
        skin_bank_path: str | Path | None = None,
    ):
        self.templates_dir = Path(templates_dir).resolve()
        self.templates_dir.mkdir(parents=True, exist_ok=True)
        self.builtin_dir = Path(builtin_dir).resolve() if builtin_dir else None
        self.skin_bank_path = Path(skin_bank_path).resolve() if skin_bank_path else None
        self._cache: dict[str, tuple[int, Any]] = {}
        self._bank_loaded: bool = False
        self._bank_hids: list[int] = []
        self._bank_mat: Any = None
        self._matrix_key: tuple[str, ...] = ()
        self._matrix: Any = None
        self._matrix_hids: list[int] = []

    def _load_skin_bank(self) -> tuple[list[int], Any]:
        if self._bank_loaded:
            return self._bank_hids, self._bank_mat
        self._bank_loaded = True
        if self.skin_bank_path is not None and self.skin_bank_path.is_file():
            self._bank_hids, self._bank_mat = load_skin_feature_bank(self.skin_bank_path)
        return self._bank_hids, self._bank_mat

    @property
    def skin_template_count(self) -> int:
        hids, _ = self._load_skin_bank()
        return len(hids)

    def iter_template_files(self) -> list[Path]:
        by_name: dict[str, Path] = {}
        if self.builtin_dir is not None and self.builtin_dir.is_dir():
            for path in self.builtin_dir.glob("*.png"):
                if _hero_id_from_stem(path.stem) is not None:
                    by_name[path.name] = path
        for path in self.templates_dir.glob("*.png"):
            if _hero_id_from_stem(path.stem) is not None:
                by_name[path.name] = path
        return [by_name[name] for name in sorted(by_name)]

    def resolve_portrait_path(self, hero_id: int) -> Path | None:
        hid = int(hero_id)
        if hid <= 0:
            return None
        user_file = (self.templates_dir / f"{hid}.png").resolve()
        if user_file.is_relative_to(self.templates_dir) and user_file.is_file():
            return user_file
        if self.builtin_dir is not None:
            builtin_file = (self.builtin_dir / f"{hid}.png").resolve()
            if builtin_file.is_relative_to(self.builtin_dir) and builtin_file.is_file():
                return builtin_file
        return None

    def list_hero_ids(self) -> list[int]:
        ids: set[int] = set()
        for path in self.iter_template_files():
            hid = _hero_id_from_stem(path.stem)
            if hid is not None:
                ids.add(hid)
        return sorted(ids)

    def save_template_crop(self, hero_id: int, crop, *, preserve_primary: bool = False) -> Path:
        if not VISION_AVAILABLE:
            raise RuntimeError("模板保存依赖 pillow 和 numpy")
        hid = int(hero_id)
        if hid <= 0:
            raise ValueError("Invalid hero_id")
        primary = self.templates_dir / f"{hid}.png"
        has_primary = primary.is_file() or (
            self.builtin_dir is not None and (self.builtin_dir / f"{hid}.png").is_file()
        )
        if preserve_primary and has_primary:
            idx = 1
            while (self.templates_dir / f"{hid}_skin{idx}.png").is_file():
                idx += 1
            dest = self.templates_dir / f"{hid}_skin{idx}.png"
        else:
            dest = primary
        crop.convert("RGB").resize((96, 96)).save(dest, format="PNG")
        self._cache[str(dest)] = (hid, _feature_vector(crop))
        self._matrix_key = ()
        return dest

    def calibrate_slot(
        self,
        image_bytes: bytes,
        layout: RoiLayout,
        side: int,
        slot_index: int,
        hero_id: int,
        *,
        preserve_primary: bool = True,
    ) -> Path:
        img = _decode_image_bytes(image_bytes)
        eff = _resolve_effective_layout(img, layout)
        boxes = eff.side_0 if int(side) == 0 else eff.side_1
        idx = int(slot_index)
        if not 0 <= idx < len(boxes):
            raise ValueError("slot_index out of range (0..14)")
        crop = _crop_normalized(img, boxes[idx])
        return self.save_template_crop(hero_id, crop, preserve_primary=preserve_primary)

    def _matrix_bundle(self) -> tuple[list[int], Any]:
        files = self.iter_template_files()
        bank_hids, bank_mat = self._load_skin_bank()
        keys = tuple(str(p) for p in files) + (f"__bank__:{len(bank_hids)}",)
        if not files and not bank_hids:
            return [], None
        if keys == self._matrix_key and self._matrix is not None:
            return self._matrix_hids, self._matrix
        hids: list[int] = []
        vecs: list[Any] = []
        for path in files:
            hid = _hero_id_from_stem(path.stem)
            if hid is None:
                continue
            cache_key = str(path)
            cached = self._cache.get(cache_key)
            if cached is None:
                with Image.open(path) as im:
                    cached = (hid, _feature_vector(im))
                self._cache[cache_key] = cached
            hids.append(cached[0])
            vecs.append(cached[1])
        parts: list[Any] = []
        if vecs:
            png_mat = np.stack(vecs, axis=0)
            parts.append(png_mat)
        if bank_mat is not None and bank_hids:
            if not parts or bank_mat.shape[1] == parts[0].shape[1]:
                parts.append(bank_mat)
                hids.extend(bank_hids)
        if not parts:
            return [], None
        self._matrix_hids = hids
        self._matrix = parts[0] if len(parts) == 1 else np.concatenate(parts, axis=0)
        self._matrix_key = keys
        return self._matrix_hids, self._matrix

    def score_crops_multiscale(self, crops: list[Any]) -> dict[int, float]:
        """Score a batch of multi-scale/offset crops in one fast matrix multiply."""
        hids, mat = self._matrix_bundle()
        if mat is None or not hids or not crops:
            return {}
        q_mat = np.stack([_feature_vector(c) for c in crops], axis=0)
        sims = (q_mat @ mat.T).max(axis=0)
        best_by_hero: dict[int, float] = {}
        for hid, sim in zip(hids, sims.tolist()):
            val = max(0.0, min(1.0, float(sim)))
            if val > best_by_hero.get(hid, -1.0):
                best_by_hero[hid] = val
        return best_by_hero

    def score_crop_all(self, crop) -> dict[int, float]:
        hids, mat = self._matrix_bundle()
        if mat is None or not hids:
            return {}
        q = _feature_vector(crop)
        sims = mat @ q
        best_by_hero: dict[int, float] = {}
        for hid, sim in zip(hids, sims.tolist()):
            val = max(0.0, min(1.0, float(sim)))
            if val > best_by_hero.get(hid, -1.0):
                best_by_hero[hid] = val
        return best_by_hero

    def match_crop(self, crop, *, threshold: float = 0.50) -> dict[str, Any]:
        scores = self.score_crop_all(crop)
        if not scores:
            return {"hero_id": None, "confidence": 0.0, "matched": False, "top3": []}
        scored = sorted(scores.items(), key=lambda item: -item[1])
        best_id, best_sim = scored[0]
        return {
            "hero_id": best_id if best_sim >= threshold else None,
            "best_guess": best_id,
            "confidence": round(best_sim, 4),
            "matched": best_sim >= threshold,
            "top3": [{"hero_id": hid, "score": round(s, 4)} for hid, s in scored[:3]],
        }


def _panel_brightness(img, x0: float, y0: float, x1: float, y1: float) -> float:
    crop = _crop_normalized(img, [x0, y0, x1, y1]).resize((24, 24))
    arr = np.asarray(crop, dtype=np.float32) / 255.0
    return float(np.mean(0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]))


def _find_bright_scroll(img, side: int) -> tuple[float, float, float, float] | None:
    """Locate the inner bright cream parchment scroll rectangle (excluding decorative curls)."""
    arr = np.asarray(img, dtype=np.float32) / 255.0
    h, w, _ = arr.shape
    y_top = int(h * 0.16)
    y_bot = int(h * 0.96)
    x_off = 0 if side == 0 else int(w * 0.68)
    x_end = int(w * 0.32) if side == 0 else w
    sub = arr[y_top:y_bot, x_off:x_end]
    cream = (sub[..., 0] > 0.70) & (sub[..., 1] > 0.66) & (sub[..., 2] > 0.52)
    ys = np.where(cream.mean(axis=1) > 0.16)[0]
    # Stricter vertical coverage (>0.42) ignores top-left/bottom-left decorative parchment curls.
    cs = np.where(cream.mean(axis=0) > 0.42)[0]
    if len(ys) < 20 or len(cs) < 20:
        cs = np.where(cream.mean(axis=0) > 0.16)[0]
    if len(ys) < 20 or len(cs) < 20:
        return None
    return (
        (x_off + int(cs[0])) / w,
        (y_top + int(ys[0])) / h,
        (x_off + int(cs[-1])) / w,
        (y_top + int(ys[-1])) / h,
    )


def _scroll_boxes(sbox: tuple[float, float, float, float], *, active: bool) -> list[list[float]]:
    sx0, sy0, sx1, sy1 = sbox
    sw, sh = sx1 - sx0, sy1 - sy0
    if active:
        return _centered_5x3_boxes(
            sx0 + 0.194 * sw,
            0.312 * sw,
            sy0 + 0.2755 * sh,
            0.1382 * sh,
            0.138 * sw,
            0.0635 * sh,
        )
    return _centered_5x3_boxes(
        sx0 + 0.194 * sw,
        0.310 * sw,
        sy0 + 0.282 * sh,
        0.1365 * sh,
        0.134 * sw,
        0.0615 * sh,
    )


def _mirror_axis_vote(arr, y0: float, y1: float, x0: float = 0.30, x1: float = 0.70) -> tuple[float, float]:
    """Find best horizontal mirror axis in [x0, x1] on never-dimming central ornamental strip."""
    h, w, _ = arr.shape
    sub = arr[int(h * y0) : int(h * y1), int(w * x0) : int(w * x1)]
    if sub.size == 0:
        return 0.5, 0.0
    prof = sub.mean(axis=(0, 2))
    n = len(prof)
    best_c, best_corr = n // 2, 0.0
    for c_idx in range(n // 3, 2 * n // 3):
        half = min(c_idx, n - 1 - c_idx)
        if half <= 10:
            continue
        left_p = prof[c_idx - half : c_idx]
        right_p = prof[c_idx + 1 : c_idx + 1 + half][::-1]
        sl = float(np.std(left_p))
        sr = float(np.std(right_p))
        if sl <= 1e-5 or sr <= 1e-5:
            continue
        corr = float(np.corrcoef(left_p, right_p)[0, 1])
        if np.isfinite(corr) and corr > best_corr:
            best_corr, best_c = corr, c_idx
    return (int(w * x0) + best_c) / max(1, w), best_corr


def detect_symmetric_landmarks(img) -> dict[str, Any]:
    """Detect and cross-verify mirror-symmetric Peak Arena BP landmarks.

    Verified symmetric anchor pairs:
    1. Top '战前准备 / EMBATTLE' golden crest (y in [0.01, 0.08]) -> x_axis_crest
    2. Central timer & turn banner (y in [0.16, 0.28]) -> x_axis_timer
    3. Top-left blue vs top-right red player banners mirrored at x_axis +/- [0.30, 0.46]
    4. Paired '上阵英雄' golden column frames at x_axis +/- half_span (never dim, never zoom)
    Derives strictly mirror-symmetric Side 0 / Side 1 5x3 circle grids with square physical-pixel radii.
    """
    arr = np.asarray(img, dtype=np.float32) / 255.0
    h, w, _ = arr.shape
    if w < 300 or h < 200:
        return {"ok": False, "reason": "image_too_small"}

    ax_crest, corr_crest = _mirror_axis_vote(arr, 0.01, 0.08)
    ax_timer, corr_timer = _mirror_axis_vote(arr, 0.16, 0.28)
    x_axis = 0.5 * (ax_crest + ax_timer)
    axis_diff = abs(ax_crest - ax_timer)
    sym_corr = min(corr_crest, corr_timer)

    # Top-left blue player banner vs top-right red player banner check around x_axis.
    bl_x0, bl_x1 = max(0, int((x_axis - 0.46) * w)), max(1, int((x_axis - 0.30) * w))
    br_x0, br_x1 = min(w - 1, int((x_axis + 0.30) * w)), min(w, int((x_axis + 0.46) * w))
    top_band = arr[int(h * 0.02) : int(h * 0.20), :]
    blue_banner_left = float(np.clip(top_band[:, bl_x0:bl_x1, 2] - top_band[:, bl_x0:bl_x1, 0], 0.0, 1.0).mean()) if bl_x1 > bl_x0 else 0.0
    red_banner_right = float(np.clip(top_band[:, br_x0:br_x1, 0] - top_band[:, br_x0:br_x1, 2], 0.0, 1.0).mean()) if br_x1 > br_x0 else 0.0
    player_banners_ok = (blue_banner_left >= 0.06) and (red_banner_right >= 0.06)

    # Paired '上阵英雄' golden column vertical borders at x_axis +/- half_span +/- fw/2.
    band = arr[int(h * 0.36) : int(h * 0.84), :]
    gold_col = np.clip(band[..., 0] - band[..., 2], 0.0, 1.0).mean(axis=0)
    best_score, half_span, fw = -1.0, 0.2065, 0.075
    best_gl, best_gr = 0.0, 0.0
    for dc in np.linspace(0.192, 0.222, 31):
        for cand_fw in np.linspace(0.066, 0.080, 8):
            lx0 = int(round((x_axis - dc - cand_fw * 0.5) * w))
            lx1 = int(round((x_axis - dc + cand_fw * 0.5) * w))
            rx0 = int(round((x_axis + dc - cand_fw * 0.5) * w))
            rx1 = int(round((x_axis + dc + cand_fw * 0.5) * w))
            if lx0 < 2 or rx1 >= w - 2:
                continue
            gl = float(gold_col[lx0 - 1 : lx0 + 2].max() + gold_col[lx1 - 1 : lx1 + 2].max())
            gr = float(gold_col[rx0 - 1 : rx0 + 2].max() + gold_col[rx1 - 1 : rx1 + 2].max())
            sc = gl + gr
            if sc > best_score:
                best_score, half_span, fw = sc, float(dc), float(cand_fw)
                best_gl, best_gr = gl, gr

    lx_i0 = max(0, int(round((x_axis - half_span - fw * 0.35) * w)))
    lx_i1 = max(lx_i0 + 1, int(round((x_axis - half_span + fw * 0.35) * w)))
    rx_i0 = min(w - 2, int(round((x_axis + half_span - fw * 0.35) * w)))
    rx_i1 = min(w, max(rx_i0 + 1, int(round((x_axis + half_span + fw * 0.35) * w))))
    v_strip = np.concatenate([arr[:, lx_i0:lx_i1], arr[:, rx_i0:rx_i1]], axis=1)
    gold_row = np.clip(v_strip[..., 0] - v_strip[..., 2], 0.0, 1.0).mean(axis=1)
    top_slice = gold_row[int(h * 0.27) : int(h * 0.36)]
    bot_slice = gold_row[int(h * 0.81) : int(h * 0.91)]
    y_top = (int(h * 0.27) + (int(np.argmax(top_slice)) if top_slice.size else 0)) / h
    y_bot = (int(h * 0.81) + (int(np.argmax(bot_slice)) if bot_slice.size else 0)) / h
    pick_y_span = y_bot - y_top

    # Symmetric scroll brightness probe around x_axis.
    l_x0 = max(0, int((x_axis - 2.25 * half_span) * w))
    l_x1 = max(l_x0 + 1, int((x_axis - 1.30 * half_span) * w))
    r_x0 = min(w - 2, int((x_axis + 1.30 * half_span) * w))
    r_x1 = min(w, max(r_x0 + 1, int((x_axis + 2.25 * half_span) * w)))
    l_lum = float(arr[int(h * 0.36) : int(h * 0.80), l_x0:l_x1].mean())
    r_lum = float(arr[int(h * 0.36) : int(h * 0.80), r_x0:r_x1].mean())
    left_active = l_lum > r_lum + 0.06
    right_active = r_lum > l_lum + 0.06

    def _make_symmetric_side_boxes(side: int, active: bool) -> list[list[float]]:
        if active:
            u_cols = (1.424, 1.786, 2.148)
            v0, dv = 0.1185, 0.1835
            rx = 0.160 * half_span
        else:
            u_cols = (1.446, 1.784, 2.122)
            v0, dv = 0.1540, 0.1650
            rx = 0.146 * half_span
        ry = rx * (w / h)
        if side == 0:
            cxs = [x_axis - u_cols[2] * half_span, x_axis - u_cols[1] * half_span, x_axis - u_cols[0] * half_span]
        else:
            cxs = [x_axis + u_cols[0] * half_span, x_axis + u_cols[1] * half_span, x_axis + u_cols[2] * half_span]
        boxes: list[list[float]] = []
        for r in range(5):
            cy = y_top + pick_y_span * (v0 + r * dv)
            for cx in cxs:
                boxes.append(
                    [
                        round(max(0.0, cx - rx), 6),
                        round(max(0.0, cy - ry), 6),
                        round(min(1.0, cx + rx), 6),
                        round(min(1.0, cy + ry), 6),
                    ]
                )
        return boxes

    rx_p = 0.153 * half_span
    ry_p = rx_p * (w / h)
    pick_boxes = {
        0: [
            [
                round(max(0.0, x_axis - half_span - rx_p), 4),
                round(max(0.0, y_top + pick_y_span * (0.194 + k * 0.176) - ry_p), 4),
                round(min(1.0, x_axis - half_span + rx_p), 4),
                round(min(1.0, y_top + pick_y_span * (0.194 + k * 0.176) + ry_p), 4),
            ]
            for k in range(5)
        ],
        1: [
            [
                round(max(0.0, x_axis + half_span - rx_p), 4),
                round(max(0.0, y_top + pick_y_span * (0.194 + k * 0.176) - ry_p), 4),
                round(min(1.0, x_axis + half_span + rx_p), 4),
                round(min(1.0, y_top + pick_y_span * (0.194 + k * 0.176) + ry_p), 4),
            ]
            for k in range(5)
        ],
    }

    ok = (
        (0.44 <= x_axis <= 0.56)
        and (axis_diff <= 0.028)
        and (sym_corr >= 0.45)
        and (best_score >= 0.32)
        and (min(best_gl, best_gr) >= 0.10)
        and (0.44 <= pick_y_span <= 0.62)
    )
    return {
        "ok": bool(ok),
        "x_axis": round(x_axis, 4),
        "x_axis_crest": round(ax_crest, 4),
        "x_axis_timer": round(ax_timer, 4),
        "axis_diff": round(axis_diff, 4),
        "sym_corr": round(sym_corr, 4),
        "half_span": round(half_span, 4),
        "frame_w": round(fw, 4),
        "pick_x_L": round(x_axis - half_span, 4),
        "pick_x_R": round(x_axis + half_span, 4),
        "pick_y_top": round(y_top, 4),
        "pick_y_bot": round(y_bot, 4),
        "pick_y_span": round(pick_y_span, 4),
        "gold_border_score": round(best_score, 4),
        "gold_left": round(best_gl, 4),
        "gold_right": round(best_gr, 4),
        "player_banners_ok": bool(player_banners_ok),
        "left_active": bool(left_active),
        "right_active": bool(right_active),
        "side_0": _make_symmetric_side_boxes(0, left_active),
        "side_1": _make_symmetric_side_boxes(1, right_active),
        "pick_boxes": pick_boxes,
    }


def _resolve_effective_layout(img, layout: RoiLayout, landmarks: dict[str, Any] | None = None) -> RoiLayout:
    """Auto-lock symmetrically onto Peak Arena BP landmarks regardless of window aspect ratio."""
    if layout.name != "peak_bp_5x3":
        return layout
    lm = landmarks if landmarks is not None else detect_symmetric_landmarks(img)
    if lm.get("ok"):
        return RoiLayout(name=layout.name, side_0=lm["side_0"], side_1=lm["side_1"])
    left_lum = _panel_brightness(img, 0.03, 0.36, 0.22, 0.80)
    right_lum = _panel_brightness(img, 0.77, 0.36, 0.97, 0.80)
    if right_lum > left_lum + 0.08:
        s1 = _find_bright_scroll(img, 1)
        if s1 is not None:
            sx0, sy0, sx1, sy1 = s1
            mid_y = (sy0 + sy1) / 2.0
            in_h = (sy1 - sy0) * 0.91
            in_w = (sx1 - sx0) * 0.93
            s0 = (max(0.0, 1.0 - sx1), mid_y - in_h / 2.0, min(0.32, max(0.0, 1.0 - sx1) + in_w), mid_y + in_h / 2.0)
            return RoiLayout(name=layout.name, side_0=_scroll_boxes(s0, active=False), side_1=_scroll_boxes(s1, active=True))
        return RoiLayout(name=layout.name, side_0=peak_bp_boxes(0, active=False), side_1=peak_bp_boxes(1, active=True))
    if left_lum > right_lum + 0.08:
        s0 = _find_bright_scroll(img, 0)
        dim_right = _centered_5x3_boxes(0.798, 0.0695, 0.403, 0.085, 0.0296, 0.0406)
        if s0 is not None:
            return RoiLayout(name=layout.name, side_0=_scroll_boxes(s0, active=True), side_1=dim_right)
        return RoiLayout(name=layout.name, side_0=peak_bp_boxes(0, active=True), side_1=dim_right)
    return layout


def _multiscale_box_crops(img, box: list[float]) -> list[Any]:
    cx = (box[0] + box[2]) * 0.5
    cy = (box[1] + box[3]) * 0.5
    rx0 = (box[2] - box[0]) * 0.5
    ry0 = (box[3] - box[1]) * 0.5
    crops = []
    for sc in (0.93, 1.00, 1.07):
        rx, ry = rx0 * sc, ry0 * sc
        for dx in (-0.005, 0.0, 0.005):
            for dy in (-0.005, 0.0, 0.005):
                crops.append(_crop_normalized(img, [cx + dx - rx, cy + dy - ry, cx + dx + rx, cy + dy + ry]))
    return crops


def _detect_pick_columns(
    img,
    template_lib: TemplateLibrary,
    *,
    preferred_hero_ids: set[int],
    pick_boxes: dict[int, list[list[float]]] | None = None,
) -> dict[str, Any]:
    """Detect picked heroes and active golden pick-prompt ring in the two '上阵英雄' columns."""
    col_x = {0: 0.293, 1: 0.707}
    slot_ys = (0.423, 0.518, 0.613, 0.708, 0.803)
    rx, ry = 0.0315, 0.043

    picked_counts = [0, 0]
    picked_heroes: dict[str, list[int | None]] = {"0": [], "1": []}
    pick_prompt_side: int | None = None
    best_gold = 0.0

    for side in (0, 1):
        used_in_col: set[int] = set()
        side_boxes = (
            pick_boxes[side]
            if pick_boxes and side in pick_boxes and len(pick_boxes[side]) == 5
            else [[col_x[side] - rx, cy - ry, col_x[side] + rx, cy + ry] for cy in slot_ys]
        )
        for box in side_boxes:
            crop = _crop_normalized(img, box)
            arr = np.asarray(crop.resize((24, 24)), dtype=np.float32) / 255.0
            inner = arr[5:19, 5:19]
            inner_std = float(np.std(inner))
            vmax = np.max(inner, axis=2)
            vmin = np.min(inner, axis=2)
            inner_sat = float(np.mean(np.where(vmax > 1e-4, (vmax - vmin) / np.maximum(vmax, 1e-4), 0.0)))
            ring_mask = np.ones((24, 24), dtype=bool)
            ring_mask[5:19, 5:19] = False
            ring = arr[ring_mask]
            gold_ring = float(((ring[:, 0] > 0.55) & (ring[:, 1] > 0.42) & ((ring[:, 0] - ring[:, 2]) > 0.22)).mean())

            if inner_std > 0.125 and inner_sat > 0.04:
                picked_counts[side] += 1
                sc = template_lib.score_crops_multiscale(_multiscale_box_crops(img, box))
                if sc:
                    ranked = sorted(
                        ((v + (0.025 if h in preferred_hero_ids else 0.0), h) for h, v in sc.items() if h not in used_in_col),
                        reverse=True,
                    )
                    if ranked and ranked[0][0] >= 0.35:
                        used_in_col.add(ranked[0][1])
                        picked_heroes[str(side)].append(ranked[0][1])
                    else:
                        picked_heroes[str(side)].append(None)
                else:
                    picked_heroes[str(side)].append(None)
            elif gold_ring > 0.10 and gold_ring > best_gold:
                best_gold = gold_ring
                pick_prompt_side = side

    return {
        "picked_counts": picked_counts,
        "picked_heroes": picked_heroes,
        "pick_prompt_side": pick_prompt_side,
    }


def _infer_bp_sequence(
    picked_counts: list[int],
    banned_counts: list[int],
    active_target_side: int | None,
    pick_prompt_side: int | None,
) -> int:
    """Infer exact 1-based BP step (1..20) from visual pick/ban counts and active turn cue."""
    from .rules import BP_RULES

    p0, p1 = picked_counts
    b0, b1 = banned_counts
    if p0 >= 5 and p1 >= 5:
        return 21

    # Simulate expected (p0, p1, b0, b1) before each step 1..20 and find best exact/closest match.
    sim_p = [0, 0]
    sim_b = [0, 0]
    best_seq = 1
    best_score = -1e9
    for rule in BP_RULES:
        err = (
            abs(sim_p[0] - p0) * 10
            + abs(sim_p[1] - p1) * 10
            + abs(sim_b[0] - b0) * 3
            + abs(sim_b[1] - b1) * 3
        )
        score = -float(err)
        if pick_prompt_side is not None:
            if rule.action_type == "Pick" and rule.target_side == pick_prompt_side:
                score += 8.0
            elif rule.action_type == "Ban":
                score -= 6.0
        elif active_target_side is not None:
            if rule.target_side == active_target_side:
                score += 2.5
            # If no golden pick ring is visible, prefer Ban steps over Pick steps when counts tie.
            if rule.action_type == "Ban":
                score += 1.0
        if score > best_score:
            best_score = score
            best_seq = rule.sequence
        if rule.action_type == "Pick":
            sim_p[rule.target_side] += rule.target_count
        else:
            sim_b[rule.target_side] += rule.target_count
    return best_seq


def _detect_own_side(img, *, x_axis: float = 0.50) -> int | None:
    """Detect own side symmetrically around x_axis: Left gold '先手' -> 0; Right blue '后手' -> 1."""
    c_left = np.asarray(_crop_normalized(img, [max(0.0, x_axis - 0.30), 0.05, max(0.02, x_axis - 0.21), 0.17]).resize((28, 28)), dtype=np.float32) / 255.0
    gold_l = float(((c_left[..., 0] > 0.55) & (c_left[..., 1] > 0.35) & ((c_left[..., 0] - c_left[..., 2]) > 0.25)).mean())
    c_right = np.asarray(_crop_normalized(img, [min(0.98, x_axis + 0.20), 0.05, min(1.0, x_axis + 0.29), 0.18]).resize((28, 28)), dtype=np.float32) / 255.0
    blue_r = float(((c_right[..., 2] > 0.45) & ((c_right[..., 2] - c_right[..., 0]) > 0.15)).mean())
    gold_r = float(((c_right[..., 0] > 0.55) & (c_right[..., 1] > 0.35) & ((c_right[..., 0] - c_right[..., 2]) > 0.25)).mean())
    if gold_l >= 0.10 and gold_l > max(blue_r, gold_r):
        return 0
    if blue_r >= 0.08 or gold_r >= 0.10:
        return 1
    return None


_CHAR_GLYPH_CACHE: dict[str, list[Any]] = {}


def _get_map_char_glyphs(map_names: dict[str, str]) -> dict[str, list[list[Any]]]:
    from PIL import ImageFont

    font_paths = [
        p
        for p in (
            r"C:\Windows\Fonts\simsun.ttc",
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
        )
        if Path(p).is_file()
    ]
    if not font_paths:
        return {}
    out: dict[str, list[list[Any]]] = {}
    for mid, name in map_names.items():
        if len(name) != 4:
            continue
        chars_vecs: list[list[Any]] = []
        for ch in name:
            if ch not in _CHAR_GLYPH_CACHE:
                vecs = []
                for fp in font_paths:
                    canvas = Image.new("L", (48, 48), 255)
                    dr = ImageDraw.Draw(canvas)
                    fnt = ImageFont.truetype(fp, 32)
                    bb = dr.textbbox((0, 0), ch, font=fnt)
                    ox = (48 - (bb[2] - bb[0])) // 2 - bb[0]
                    oy = (48 - (bb[3] - bb[1])) // 2 - bb[1]
                    dr.text((ox, oy), ch, fill=0, font=fnt)
                    dr.text((ox + 1, oy), ch, fill=0, font=fnt)
                    arr = 1.0 - (np.asarray(canvas, dtype=np.float32) / 255.0)
                    ys = np.where(arr.max(axis=1) > 0.25)[0]
                    xs = np.where(arr.max(axis=0) > 0.25)[0]
                    if len(ys) >= 2 and len(xs) >= 2:
                        crop = Image.fromarray((arr[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1] * 255).astype(np.uint8)).resize((16, 16))
                        v = np.asarray(crop, dtype=np.float32).reshape(-1)
                        v -= float(v.mean())
                        n = float(np.linalg.norm(v))
                        vecs.append(v / n if n > 1e-6 else v)
                _CHAR_GLYPH_CACHE[ch] = vecs
            chars_vecs.append(_CHAR_GLYPH_CACHE[ch])
        out[str(mid)] = chars_vecs
    return out


def _detect_map_by_title_ocr(img, map_names: dict[str, str] | None, *, x_axis: float = 0.50) -> tuple[int | None, float]:
    """Match the 4 Chinese characters on the map card's cream title strip centered on x_axis."""
    if not map_names:
        return None, 0.0
    char_lib = _get_map_char_glyphs(map_names)
    if not char_lib:
        return None, 0.0
    w, h = img.size
    arr = np.asarray(img, dtype=np.float32) / 255.0
    y0_p, y1_p = int(h * 0.53), int(h * 0.68)
    flank = np.concatenate(
        [
            arr[y0_p:y1_p, max(0, int(w * (x_axis - 0.11))) : max(1, int(w * (x_axis - 0.065)))],
            arr[y0_p:y1_p, min(w - 2, int(w * (x_axis + 0.065))) : min(w, int(w * (x_axis + 0.11)))],
        ],
        axis=1,
    )
    flank_lum = 0.299 * flank[..., 0] + 0.587 * flank[..., 1] + 0.114 * flank[..., 2]
    ys = np.where(flank_lum.mean(axis=1) > 0.58)[0]
    if len(ys) < 5:
        return None, 0.0
    runs: list[tuple[int, int]] = []
    s_i = 0
    for k in range(1, len(ys)):
        if ys[k] - ys[k - 1] > 3:
            runs.append((int(ys[s_i]), int(ys[k - 1])))
            s_i = k
    runs.append((int(ys[s_i]), int(ys[-1])))
    ry0, ry1 = max(runs, key=lambda r: r[1] - r[0])
    if ry1 - ry0 < 6:
        return None, 0.0
    ty0, ty1 = y0_p + ry0, y0_p + ry1
    t_sub = arr[ty0 : ty1 + 1, max(0, int(w * (x_axis - 0.07))) : min(w, int(w * (x_axis + 0.07)))]
    gray = 0.299 * t_sub[..., 0] + 0.587 * t_sub[..., 1] + 0.114 * t_sub[..., 2]
    bg = float(np.percentile(gray, 85))
    ink = np.clip((bg - gray) / max(0.15, bg), 0.0, 1.0)
    ink_bin = np.where(ink > 0.30, ink, 0.0)
    iys = np.where(ink_bin.max(axis=1) > 0.30)[0]
    ixs = np.where(ink_bin.max(axis=0) > 0.30)[0]
    if len(iys) < 4 or len(ixs) < 12:
        return None, 0.0
    tight = ink_bin[iys[0] : iys[-1] + 1, ixs[0] : ixs[-1] + 1]
    tw = tight.shape[1]
    q_chars = []
    for ci in range(4):
        c_slice = tight[:, int(ci * tw / 4) : int((ci + 1) * tw / 4)]
        cys = np.where(c_slice.max(axis=1) > 0.25)[0]
        cxs = np.where(c_slice.max(axis=0) > 0.25)[0]
        if len(cys) >= 2 and len(cxs) >= 2:
            c_slice = c_slice[cys[0] : cys[-1] + 1, cxs[0] : cxs[-1] + 1]
        im_c = Image.fromarray((c_slice * 255).astype(np.uint8)).resize((16, 16))
        v = np.asarray(im_c, dtype=np.float32).reshape(-1)
        v -= float(v.mean())
        vn = float(np.linalg.norm(v))
        q_chars.append(v / vn if vn > 1e-6 else v)
    best_score = -1.0
    best_mid: int | None = None
    for mid, c_refs in char_lib.items():
        if not str(mid).isdigit():
            continue
        score = sum(max(float(np.dot(q_chars[i], rv)) for rv in c_refs[i]) for i in range(4)) / 4.0
        if score > best_score:
            best_score = score
            best_mid = int(mid)
    if best_score >= 0.45 and best_mid is not None:
        return best_mid, round(best_score, 4)
    return None, round(max(0.0, best_score), 4)


def _map_sig_vec(crop):
    arr = np.asarray(crop.convert("RGB").resize((10, 6)), dtype=np.float32) / 255.0
    vec = arr.reshape(-1)
    vec = vec - float(vec.mean())
    n = float(np.linalg.norm(vec))
    return vec / n if n > 1e-6 else vec


def _detect_map_id(
    img,
    map_signatures: dict[str, list[float]] | None,
    map_names: dict[str, str] | None = None,
    *,
    x_axis: float = 0.50,
) -> tuple[int | None, float]:
    """First match 4-char Chinese map title banner centered on x_axis; fall back to 10x6 color signature."""
    ocr_mid, ocr_conf = _detect_map_by_title_ocr(img, map_names, x_axis=x_axis)
    if ocr_mid is not None and ocr_conf >= 0.45:
        return ocr_mid, ocr_conf
    if not map_signatures:
        return None, 0.0
    w, h = img.size
    best_sim = -1.0
    best_mid: int | None = None
    parsed = [(int(mid), np.asarray(sig, dtype=np.float32)) for mid, sig in map_signatures.items() if str(mid).isdigit()]
    if not parsed:
        return None, 0.0
    for y0 in (0.615, 0.628, 0.640, 0.665):
        thumb = img.crop((max(0, int(w * (x_axis - 0.115))), int(h * y0), min(w, int(w * (x_axis + 0.115))), int(h * (y0 + 0.128))))
        q = _map_sig_vec(thumb)
        for mid, ref in parsed:
            if ref.shape == q.shape:
                s = float(np.dot(q, ref))
                if s > best_sim:
                    best_sim = s
                    best_mid = mid
    if best_sim >= 0.72 and best_mid is not None:
        return best_mid, round(best_sim, 4)
    return None, round(max(0.0, best_sim), 4)


def recognize_image(
    image_bytes: bytes,
    layout: RoiLayout,
    template_lib: TemplateLibrary,
    *,
    threshold: float = 0.35,
    preferred_hero_ids: list[int] | set[int] | None = None,
    own_box_hero_ids: list[int] | set[int] | None = None,
    map_signatures: dict[str, list[float]] | None = None,
    map_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Recognize both 15-hero rosters, map, symmetric landmarks, and slot statuses from a screenshot."""
    img = _decode_image_bytes(image_bytes)
    lm = detect_symmetric_landmarks(img)
    eff = _resolve_effective_layout(img, layout, landmarks=lm)
    pref_set = {int(h) for h in preferred_hero_ids} if preferred_hero_ids else set()
    own_set = {int(h) for h in own_box_hero_ids if int(h) < 900000} if own_box_hero_ids else set()
    if lm.get("ok"):
        active_target_side = 0 if lm.get("left_active") and not lm.get("right_active") else (1 if lm.get("right_active") else None)
    else:
        left_lum = _panel_brightness(img, 0.03, 0.36, 0.22, 0.80)
        right_lum = _panel_brightness(img, 0.77, 0.36, 0.97, 0.80)
        active_target_side = 0 if left_lum > right_lum + 0.08 else (1 if right_lum > left_lum + 0.08 else None)

    sym_x = float(lm.get("x_axis") or 0.50) if lm.get("ok") else 0.50
    detected_own_side = _detect_own_side(img, x_axis=sym_x)
    detected_map_id, map_confidence = _detect_map_id(img, map_signatures, map_names, x_axis=sym_x)
    pick_info = _detect_pick_columns(
        img,
        template_lib,
        preferred_hero_ids=pref_set,
        pick_boxes=lm.get("pick_boxes") if lm.get("ok") else None,
    )

    symmetry_audit = {
        k: v
        for k, v in lm.items()
        if k not in ("side_0", "side_1", "pick_boxes")
    }
    result: dict[str, Any] = {
        "vision_available": True,
        "image_size": list(img.size),
        "template_count": len(template_lib.list_hero_ids()),
        "skin_template_count": template_lib.skin_template_count,
        "threshold": threshold,
        "effective_layout": eff.as_dict(),
        "symmetry_audit": symmetry_audit,
        "detected_first_side": detected_own_side,
        "detected_own_side": detected_own_side,
        "active_target_side": active_target_side,
        "detected_map_id": detected_map_id,
        "map_confidence": map_confidence,
        "sides": {},
    }

    for side_idx, (side_key, boxes) in enumerate((("0", eff.side_0), ("1", eff.side_1))):
        raw_statuses = [_slot_status(_crop_normalized(img, box)) for box in boxes]
        # On verified Peak Arena BP screens, enforce strict monotonic list order:
        # [0 .. P-1 = picked ('上阵')] + [P .. 14-B = available] + [15-B .. 14 = banned ('禁用')].
        # This prevents blue-haired dimmed heroes (e.g. 雅希 / 狺) in mid-grid from false 'picked' tags!
        if lm.get("ok") and len(raw_statuses) == 15:
            p_col = min(5, int(pick_info["picked_counts"][side_idx]))
            ban_tail = 0
            for rev_i in range(14, p_col - 1, -1):
                is_ban = raw_statuses[rev_i]["status"] == "banned" or (
                    rev_i % 3 == 0 and rev_i - 1 >= p_col and raw_statuses[rev_i - 1]["status"] == "banned"
                )
                if is_ban:
                    ban_tail += 1
                else:
                    break
            for idx, st in enumerate(raw_statuses):
                if idx < p_col:
                    st["status"] = "picked"
                elif idx >= 15 - ban_tail:
                    st["status"] = "banned"
                else:
                    st["status"] = "available"

        use_own_prior = bool(own_set) and detected_own_side == side_idx
        slot_raw_scores: list[dict[int, float]] = []
        slot_scores: list[dict[int, float]] = []
        slot_statuses: list[dict[str, Any]] = []
        for box, st in zip(boxes, raw_statuses):
            slot_statuses.append(st)
            if st["status"] in ("banned", "picked"):
                slot_raw_scores.append({})
                slot_scores.append({})
                continue
            sc = template_lib.score_crops_multiscale(_multiscale_box_crops(img, box))
            slot_raw_scores.append(sc)
            merged = {
                hid: val
                + (0.025 if hid in pref_set else 0.0)
                + (0.045 if (use_own_prior and hid in own_set) else 0.0)
                for hid, val in sc.items()
            }
            slot_scores.append(merged)

        # On verified BP screens, inactive 55%-dimmed scroll compresses contrast slightly (~0.08 lower cosine).
        side_is_dimmed = bool(lm.get("ok")) and (
            (side_idx == 0 and lm.get("right_active")) or (side_idx == 1 and lm.get("left_active"))
        )
        eff_threshold = min(threshold, 0.27) if side_is_dimmed else threshold

        # Compute per-slot top-2 boosted scores for low-confidence ambiguity rejection.
        slot_top2: list[tuple[tuple[int, float] | None, tuple[int, float] | None]] = []
        for sc in slot_scores:
            if not sc:
                slot_top2.append((None, None))
                continue
            top2 = sorted(sc.items(), key=lambda item: -item[1])[:2]
            slot_top2.append((top2[0], top2[1] if len(top2) > 1 else None))

        # Greedy unique-per-side assignment (Peak Arena boxes never duplicate heroes).
        candidates: list[tuple[float, float, int, int]] = []
        for idx, sc in enumerate(slot_scores):
            raw_sc = slot_raw_scores[idx]
            t1, t2 = slot_top2[idx]
            for hid, val in sc.items():
                if val < eff_threshold:
                    continue
                raw_val = raw_sc.get(hid, val)
                # Reject ambiguous low-confidence ties (prevents uncalibrated skins from hijacking wrong heroes).
                other_best = (
                    (t2[1] if t2 is not None else 0.0)
                    if (t1 is not None and t1[0] == hid)
                    else (t1[1] if t1 is not None else 0.0)
                )
                margin = val - other_best
                if raw_val < 0.45 and margin < 0.025 and not (use_own_prior and hid in own_set and raw_val >= 0.30):
                    continue
                candidates.append((val, raw_val, idx, hid))
        candidates.sort(key=lambda item: -item[0])

        assigned: dict[int, tuple[int, float]] = {}
        used_heroes: set[int] = set()
        for val, raw_val, idx, hid in candidates:
            if idx in assigned or hid in used_heroes:
                continue
            assigned[idx] = (hid, min(1.0, raw_val))
            used_heroes.add(hid)

        slots_out = []
        for idx, box in enumerate(boxes):
            sc = slot_scores[idx]
            raw_sc = slot_raw_scores[idx]
            ranked = sorted(sc.items(), key=lambda item: -item[1])
            st = slot_statuses[idx]
            if idx in assigned:
                hid, conf = assigned[idx]
                matched = True
            else:
                hid = None
                conf = min(1.0, raw_sc.get(ranked[0][0], 0.0)) if ranked else 0.0
                matched = False
            slots_out.append(
                {
                    "slot": idx,
                    "box": box,
                    "hero_id": hid,
                    "best_guess": ranked[0][0] if ranked else None,
                    "confidence": round(max(0.0, conf), 4),
                    "matched": matched,
                    "status": st["status"],
                    "brightness": st["brightness"],
                    "saturation": st["saturation"],
                    "top3": [{"hero_id": h, "score": round(min(1.0, s), 4)} for h, s in ranked[:3]],
                }
            )
        result["sides"][side_key] = slots_out

    scroll_picked_counts = [
        sum(1 for x in result["sides"]["0"] if x["status"] == "picked"),
        sum(1 for x in result["sides"]["1"] if x["status"] == "picked"),
    ]
    effective_picked_counts = [
        max(pick_info["picked_counts"][0], scroll_picked_counts[0]),
        max(pick_info["picked_counts"][1], scroll_picked_counts[1]),
    ]
    banned_counts = [
        sum(1 for x in result["sides"]["0"] if x["status"] == "banned"),
        sum(1 for x in result["sides"]["1"] if x["status"] == "banned"),
    ]
    result["picked_counts"] = effective_picked_counts
    result["picked_heroes"] = pick_info["picked_heroes"]
    result["pick_prompt_side"] = pick_info["pick_prompt_side"]
    result["banned_counts"] = banned_counts
    result["inferred_sequence"] = _infer_bp_sequence(
        effective_picked_counts,
        banned_counts,
        active_target_side,
        pick_info["pick_prompt_side"],
    )
    return result
