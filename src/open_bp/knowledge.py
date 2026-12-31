"""Loader and integrity verifier for local configuration and model tensors."""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

QUANT_SCALE = 2048.0


def default_pack_dir() -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "knowledge_pack")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "knowledge_pack")
    here = Path(__file__).resolve()
    candidates.extend(
        [
            here.parents[2] / "knowledge_pack",
            Path.cwd() / "knowledge_pack",
            Path.cwd() / "open_bp_assistant" / "knowledge_pack",
        ]
    )
    for path in candidates:
        if (path / "manifest.json").is_file():
            return path
    return candidates[0]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack_file_matches_sha256(path: Path, expected: str) -> tuple[bool, str]:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest == expected:
        return True, digest
    if path.suffix.lower() == ".json":
        normalized = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        if normalized == expected:
            return True, normalized
    return False, digest


def _unpack_model_blob(raw_compressed: bytes) -> dict[str, Any]:
    buf = memoryview(zlib.decompress(raw_compressed))
    if bytes(buf[:4]) != b"OBP3":
        raise ValueError("Invalid model binary header.")
    n_h, n_m, d_lat, n_lad = struct.unpack_from("<4H", buf, 4)
    off = 12

    heroes = list(struct.unpack_from(f"<{n_h}I", buf, off))
    off += 4 * n_h
    ladder = list(struct.unpack_from(f"<{n_lad}I", buf, off))
    off += 4 * n_lad
    role_bits = list(struct.unpack_from(f"<{n_h}B", buf, off))
    off += n_h
    tier_rank = list(struct.unpack_from(f"<{n_h}B", buf, off))
    off += n_h
    map_ids = struct.unpack_from(f"<{n_m}H", buf, off)
    off += 2 * n_m

    inv = 1.0 / QUANT_SCALE
    risk = [v * inv for v in struct.unpack_from("<5h", buf, off)]
    off += 10
    cross_flat = [v * inv for v in struct.unpack_from("<6h", buf, off)]
    off += 12
    cross_w = (tuple(cross_flat[:3]), tuple(cross_flat[3:]))

    maps: dict[str, list[float]] = {}
    for mid in map_ids:
        maps[str(mid)] = [v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)]
        off += 2 * n_h

    pair: list[list[float]] = []
    for _ in range(n_h):
        pair.append([v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)])
        off += 2 * n_h

    counter: list[list[float]] = []
    for _ in range(n_h):
        counter.append([v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)])
        off += 2 * n_h

    step_map: dict[str, tuple[tuple[float, ...], ...]] = {}
    for mid in map_ids:
        rows_st = []
        for _ in range(20):
            rows_st.append(tuple(v * inv for v in struct.unpack_from(f"<{d_lat}h", buf, off)))
            off += 2 * d_lat
        step_map[str(mid)] = tuple(rows_st)

    board_emb = []
    for _k in range(2):
        k_groups = []
        for _g in range(5):
            g_heroes = []
            for _h in range(n_h):
                g_heroes.append(tuple(v * inv for v in struct.unpack_from(f"<{d_lat}h", buf, off)))
                off += 2 * d_lat
            k_groups.append(tuple(g_heroes))
        board_emb.append(tuple(k_groups))

    w_out = []
    for _k in range(2):
        k_rows = []
        for _h in range(n_h):
            k_rows.append(tuple(v * inv for v in struct.unpack_from(f"<{d_lat}h", buf, off)))
            off += 2 * d_lat
        w_out.append(tuple(k_rows))

    b_out = []
    for _k in range(2):
        b_out.append(tuple(v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)))
        off += 2 * n_h

    if off != len(buf):
        raise ValueError("Model checkpoint length mismatch.")

    return {
        "heroes": heroes,
        "ladder": ladder,
        "index": {int(h): i for i, h in enumerate(heroes)},
        "latent_dim": int(d_lat),
        "role_bits": role_bits,
        "tier_rank": tier_rank,
        "risk": risk,
        "cross_w": cross_w,
        "maps": maps,
        "pair": pair,
        "counter": counter,
        "step_map": step_map,
        "board_emb": tuple(board_emb),
        "w_out": tuple(w_out),
        "b_out": tuple(b_out),
    }


@dataclass(slots=True)
class KnowledgePack:
    pack_dir: Path
    manifest: dict[str, Any]
    catalog: dict[str, Any]
    weights: dict[str, Any]
    tag_labels: dict[str, str]
    variants: list[dict[str, Any]]
    variants_by_id: dict[str, dict[str, Any]]
    hero_profiles: dict[int, dict[str, Any]]
    graybox_risks: dict[int, list[dict[str, Any]]]
    presets: list[dict[str, Any]]
    presets_by_id: dict[str, dict[str, Any]]
    skeletons: list[dict[str, Any]]
    synergy_pairs: list[dict[str, Any]]
    anti_synergy_pairs: list[dict[str, Any]]

    def hero_name(self, hero_id: int) -> str:
        hid = int(hero_id)
        if hid >= 920000:
            return "已禁用"
        if hid >= 900000:
            return "待校皮肤"
        return str(self.catalog.get("heroes", {}).get(str(hid), f"英雄#{hid}"))

    def map_name(self, map_id: int) -> str:
        return str(self.catalog.get("maps", {}).get(str(int(map_id)), f"地图#{map_id}"))

    def applicable_variants(self, hero_id: int) -> list[dict[str, Any]]:
        hid = int(hero_id)
        return [
            v
            for v in self.variants
            if v.get("universal") or hid in [int(x) for x in v.get("applies_to_heroes") or []]
        ]

    def effective_hero_tags(self, hero_id: int, variant_ids: list[str] | tuple[str, ...] = ()) -> tuple[set[str], float]:
        base = self.hero_profiles.get(int(hero_id), {})
        tags = set(base.get("tags") or [])
        complexity = float(base.get("complexity", 0.5))
        for vid in variant_ids:
            spec = self.variants_by_id.get(vid)
            if not spec:
                continue
            if not spec.get("universal") and int(hero_id) not in [int(x) for x in spec.get("applies_to_heroes") or []]:
                continue
            tags.difference_update(spec.get("tags_remove") or [])
            tags.update(spec.get("tags_add") or [])
        if "high_variance" in tags:
            complexity = min(1.0, complexity + 0.12)
        if "stable_stat" in tags:
            complexity = max(0.0, complexity - 0.10)
        return tags, complexity

    def sample_draft(self, index: int = 0) -> dict[str, Any]:
        samples = self.catalog.get("samples") or []
        if not samples:
            raise ValueError("No sample drafts available.")
        return json.loads(json.dumps(samples[index % len(samples)]))

    def active_weight_heroes(self) -> list[int]:
        base = [int(h) for h in (self.weights.get("heroes") or [])]
        seen = set(base)
        catalog_ids = {int(k) for k in (self.catalog.get("heroes") or {}) if str(k).isdigit()}
        cold_start = sorted(
            (
                hid
                for hid, prof in self.hero_profiles.items()
                if hid in catalog_ids and hid not in seen and prof.get("cold_start_proxies")
            ),
            reverse=True,
        )
        return base + cold_start

    def active_ladder_heroes(self) -> list[int]:
        base = [int(h) for h in (self.weights.get("ladder") or self.weights.get("heroes") or [])]
        seen = set(base)
        catalog_ids = {int(k) for k in (self.catalog.get("heroes") or {}) if str(k).isdigit()}
        cold_start = sorted(
            (
                hid
                for hid, prof in self.hero_profiles.items()
                if hid in catalog_ids and hid not in seen and prof.get("cold_start_proxies")
            ),
            reverse=True,
        )
        return cold_start + base

    def public_metadata(self) -> dict[str, Any]:
        return {
            "pack_id": self.manifest.get("pack_id"),
            "version": self.manifest.get("version"),
            "schema_version": self.manifest.get("schema_version"),
            "hero_count": len(self.catalog.get("heroes") or {}),
            "map_count": len(self.catalog.get("maps") or {}),
        }


def verify_pack_integrity(pack_dir: Path) -> dict[str, Any]:
    manifest_path = pack_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest.json in {pack_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    if not files:
        raise ValueError("manifest.json lists no files.")
    checked: list[str] = []
    for rel, meta in files.items():
        target = (pack_dir / rel).resolve()
        if not target.is_relative_to(pack_dir.resolve()):
            raise ValueError(f"Invalid path in manifest: {rel}")
        if not target.is_file():
            raise FileNotFoundError(f"File missing: {rel}")
        expected = meta.get("sha256")
        ok, digest = pack_file_matches_sha256(target, expected)
        if not ok:
            raise ValueError(f"Checksum mismatch for {rel}: expected {expected}, got {digest}")
        checked.append(rel)
    return {"ok": True, "pack_id": manifest.get("pack_id"), "version": manifest.get("version"), "verified_files": checked}


def load_knowledge_pack(pack_dir: str | Path | None = None, *, verify_hashes: bool = True) -> KnowledgePack:
    root = Path(pack_dir).resolve() if pack_dir else default_pack_dir().resolve()
    if verify_hashes:
        verify_pack_integrity(root)

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    catalog = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    variants_doc = json.loads((root / "variants.json").read_text(encoding="utf-8"))
    presets_doc = json.loads((root / "presets.json").read_text(encoding="utf-8"))
    skeletons_doc = json.loads((root / "skeletons.json").read_text(encoding="utf-8"))
    combos_path = root / "combos.json"
    combos_doc = json.loads(combos_path.read_text(encoding="utf-8")) if combos_path.is_file() else {}
    weights = _unpack_model_blob((root / "model.dat").read_bytes())

    variants = list(variants_doc.get("variants") or [])
    variants_by_id = {v["variant_id"]: v for v in variants}
    hero_profiles = {int(k): v for k, v in (variants_doc.get("hero_profiles") or {}).items()}
    graybox_risks: dict[int, list[dict[str, Any]]] = {}
    for risk in variants_doc.get("graybox_risks") or []:
        hid = int(risk["hero_id"])
        graybox_risks.setdefault(hid, []).append(risk)

    presets = list(presets_doc.get("presets") or [])
    presets_by_id = {p["id"]: p for p in presets}
    skeletons = list(skeletons_doc.get("skeletons") or [])

    return KnowledgePack(
        pack_dir=root,
        manifest=manifest,
        catalog=catalog,
        weights=weights,
        tag_labels=dict(variants_doc.get("tag_labels") or {}),
        variants=variants,
        variants_by_id=variants_by_id,
        hero_profiles=hero_profiles,
        graybox_risks=graybox_risks,
        presets=presets,
        presets_by_id=presets_by_id,
        skeletons=skeletons,
        synergy_pairs=list(combos_doc.get("synergy_pairs") or []),
        anti_synergy_pairs=list(combos_doc.get("anti_synergy_pairs") or []),
    )
