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

FIXED_SCALE = 1024.0


def feature_key(tag: str) -> int:
    return int.from_bytes(
        hashlib.blake2b(tag.encode("utf-8"), digest_size=8, person=b"obp-k2").digest(),
        "little",
    )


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


def _unpack_model_blob(raw_compressed: bytes) -> dict[str, Any]:
    buf = memoryview(zlib.decompress(raw_compressed))
    if bytes(buf[:4]) != b"OBP2":
        raise ValueError("Invalid model binary header.")
    n_h, n_m, n_ctx, n_rel, n_lad = struct.unpack_from("<5H", buf, 4)
    off = 14

    heroes = list(struct.unpack_from(f"<{n_h}I", buf, off))
    off += 4 * n_h
    ladder = list(struct.unpack_from(f"<{n_lad}I", buf, off))
    off += 4 * n_lad
    role_bits = list(struct.unpack_from(f"<{n_h}B", buf, off))
    off += n_h
    tier_rank = list(struct.unpack_from(f"<{n_h}B", buf, off))
    off += n_h

    inv = 1.0 / FIXED_SCALE
    risk = [v * inv for v in struct.unpack_from("<5h", buf, off)]
    off += 10
    shared = [v * inv for v in struct.unpack_from("<16h", buf, off)]
    off += 32

    map_ids = struct.unpack_from(f"<{n_m}H", buf, off)
    off += 2 * n_m
    maps: dict[str, list[float]] = {}
    for mid in map_ids:
        maps[str(mid)] = [v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)]
        off += 2 * n_h

    pair: list[list[float]] = []
    for _ in range(n_h):
        pair.append([v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)])
        off += 2 * n_h

    ctx_hashes = struct.unpack_from(f"<{n_ctx}Q", buf, off)
    off += 8 * n_ctx
    ctx_hash: dict[int, list[float]] = {}
    for kh in ctx_hashes:
        ctx_hash[int(kh)] = [v * inv for v in struct.unpack_from(f"<{n_h}h", buf, off)]
        off += 2 * n_h

    rel_hashes = struct.unpack_from(f"<{n_rel}Q", buf, off)
    off += 8 * n_rel
    rel_vals = struct.unpack_from(f"<{n_rel}h", buf, off)
    rel_hash = {int(kh): v * inv for kh, v in zip(rel_hashes, rel_vals)}

    return {
        "heroes": heroes,
        "ladder": ladder,
        "index": {int(h): i for i, h in enumerate(heroes)},
        "role_bits": role_bits,
        "tier_rank": tier_rank,
        "risk": risk,
        "shared": shared,
        "maps": maps,
        "pair": pair,
        "ctx_hash": ctx_hash,
        "rel_hash": rel_hash,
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
        digest = sha256_file(target)
        expected = meta.get("sha256")
        if digest != expected:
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
    )
