"""User profile schema, strict validation, atomic persistence, and snapshot rollback."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from .knowledge import KnowledgePack

TierType = Literal["core", "playable", "fallback", "pure_bait"]
VALID_TIERS: tuple[str, ...] = ("core", "playable", "fallback", "pure_bait")
TIER_LABELS: dict[str, str] = {
    "core": "偏好",
    "playable": "正常",
    "fallback": "低练度",
    "pure_bait": "绝不用(Ban)",
}
TIER_ALIASES: dict[str, TierType] = {
    "preferred": "core",
    "偏好": "core",
    "normal": "playable",
    "正常": "playable",
    "low": "fallback",
    "低练度": "fallback",
    "never": "pure_bait",
    "ban": "pure_bait",
    "绝不用": "pure_bait",
    "绝不用(Ban)": "pure_bait",
}
MAX_OVERLAY_RULES = 20
DELTA_LIMIT = 2.0


def _clamp_delta(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num != num:  # NaN
        return 0.0
    return max(-DELTA_LIMIT, min(DELTA_LIMIT, round(num, 4)))


def _clamp_unit(value: Any, default: float = 0.5) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return max(0.0, min(1.0, round(num, 4)))


def _clean_int_list(values: Any, *, limit: int | None = None) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    if not isinstance(values, (list, tuple)):
        return out
    for v in values:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n > 0 and n not in seen:
            seen.add(n)
            out.append(n)
            if limit is not None and len(out) >= limit:
                break
    return out


@dataclass(slots=True)
class HeroConfig:
    tier: TierType = "playable"
    variants: list[str] = field(default_factory=list)
    star: int = 6
    note: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, *, valid_variants: set[str] | None = None) -> "HeroConfig":
        if not isinstance(raw, dict):
            return cls()
        raw_tier = str(raw.get("tier") or "playable").strip()
        tier = TIER_ALIASES.get(raw_tier, raw_tier)
        if tier not in VALID_TIERS:
            tier = "playable"
        variants = []
        seen = set()
        for v in raw.get("variants") or []:
            sv = str(v)
            if sv in seen:
                continue
            if valid_variants is not None and sv not in valid_variants:
                continue
            seen.add(sv)
            variants.append(sv)
        try:
            star = int(raw.get("star", 6))
        except (TypeError, ValueError):
            star = 6
        star = max(1, min(6, star))
        note = str(raw.get("note") or "")[:200]
        return cls(tier=tier, variants=variants, star=star, note=note)  # type: ignore[arg-type]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OverlayRule:
    id: str
    description: str
    when: dict[str, Any] = field(default_factory=dict)
    effect: dict[str, Any] = field(default_factory=dict)
    source: str = "manual"

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, index: int = 0) -> "OverlayRule":
        if not isinstance(raw, dict):
            raise ValueError("Overlay rule must be a dict.")
        rid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(raw.get("id") or f"rule_{index + 1}"))[:48]
        description = str(raw.get("description") or "自定义规则")[:180]
        when_raw = raw.get("when") if isinstance(raw.get("when"), dict) else {}
        when: dict[str, Any] = {}
        if when_raw.get("own_has_heroes"):
            when["own_has_heroes"] = _clean_int_list(when_raw["own_has_heroes"], limit=5)
        if when_raw.get("own_lacks_heroes"):
            when["own_lacks_heroes"] = _clean_int_list(when_raw["own_lacks_heroes"], limit=5)
        if when_raw.get("enemy_has_heroes"):
            when["enemy_has_heroes"] = _clean_int_list(when_raw["enemy_has_heroes"], limit=5)
        if when_raw.get("enemy_has_tags"):
            when["enemy_has_tags"] = [str(t)[:40] for t in list(when_raw["enemy_has_tags"])[:4]]
        if when_raw.get("own_has_tags"):
            when["own_has_tags"] = [str(t)[:40] for t in list(when_raw["own_has_tags"])[:4]]
        if when_raw.get("map_ids"):
            when["map_ids"] = _clean_int_list(when_raw["map_ids"], limit=12)

        effect_raw = raw.get("effect") if isinstance(raw.get("effect"), dict) else {}
        effect: dict[str, Any] = {"delta": _clamp_delta(effect_raw.get("delta", 0.0))}
        if effect_raw.get("reason"):
            effect["reason"] = str(effect_raw["reason"])[:120]
        source = str(raw.get("source") or "manual")[:24]
        return cls(id=rid, description=description, when=when, effect=effect, source=source)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_llm_settings() -> dict[str, Any]:
    return {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "api_key": "",
        "enable_live_commentary": False,
    }


def _clean_llm_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = default_llm_settings()
    if not isinstance(raw, dict):
        return cfg
    url = str(raw.get("base_url") or cfg["base_url"]).strip().rstrip("/")
    if url.startswith(("http://", "https://")):
        cfg["base_url"] = url[:240]
    model = str(raw.get("model") or cfg["model"]).strip()
    if model:
        cfg["model"] = model[:120]
    if "api_key" in raw:
        cfg["api_key"] = str(raw.get("api_key") or "").strip()[:300]
    cfg["enable_live_commentary"] = bool(raw.get("enable_live_commentary", False))
    return cfg


@dataclass(slots=True)
class UserProfile:
    profile_name: str
    own_box: list[int]
    heroes: dict[str, HeroConfig]
    preset: str = "balanced"
    tolerance: float = 0.45
    must_ban: list[int] = field(default_factory=list)
    rules_overlay: list[OverlayRule] = field(default_factory=list)
    llm_settings: dict[str, Any] = field(default_factory=default_llm_settings)
    updated_at: float = field(default_factory=time.time)

    def hero_config(self, hero_id: int) -> HeroConfig:
        return self.heroes.get(str(int(hero_id))) or HeroConfig()

    def tier_of(self, hero_id: int) -> TierType:
        return self.hero_config(hero_id).tier

    def variants_of(self, hero_id: int) -> list[str]:
        return list(self.hero_config(hero_id).variants)

    def llm_enabled(self) -> bool:
        key = str(self.llm_settings.get("api_key") or "").strip()
        url = str(self.llm_settings.get("base_url") or "").lower()
        return bool(key) or ("localhost" in url or "127.0.0.1" in url)

    def as_dict(self, *, redact_key: bool = False) -> dict[str, Any]:
        llm = dict(self.llm_settings)
        if redact_key:
            key = llm.get("api_key") or ""
            llm["has_api_key"] = bool(key)
            llm["api_key"] = ""
        return {
            "schema_version": 1,
            "profile_name": self.profile_name,
            "own_box": list(self.own_box),
            "heroes": {k: v.as_dict() for k, v in self.heroes.items()},
            "preset": self.preset,
            "tolerance": self.tolerance,
            "must_ban": list(self.must_ban),
            "rules_overlay": [r.as_dict() for r in self.rules_overlay],
            "llm_settings": llm,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], pack: KnowledgePack | None = None) -> "UserProfile":
        valid_variants = set(pack.variants_by_id.keys()) if pack else None
        valid_presets = set(pack.presets_by_id.keys()) if pack else {"balanced"}
        own_box = _clean_int_list(raw.get("own_box"), limit=15)
        heroes_raw = raw.get("heroes") if isinstance(raw.get("heroes"), dict) else {}
        heroes = {
            str(int(k)): HeroConfig.from_dict(v, valid_variants=valid_variants)
            for k, v in heroes_raw.items()
            if str(k).isdigit()
        }
        for hid in own_box:
            heroes.setdefault(str(hid), HeroConfig())
        preset = str(raw.get("preset") or "balanced")
        if preset not in valid_presets:
            preset = "balanced"
        rules_raw = raw.get("rules_overlay") or []
        rules: list[OverlayRule] = []
        for idx, item in enumerate(rules_raw[:MAX_OVERLAY_RULES]):
            if isinstance(item, dict):
                rules.append(OverlayRule.from_dict(item, index=idx))
        return cls(
            profile_name=str(raw.get("profile_name") or "默认盒子配置")[:60],
            own_box=own_box,
            heroes=heroes,
            preset=preset,
            tolerance=_clamp_unit(raw.get("tolerance", 0.45), 0.45),
            must_ban=_clean_int_list(raw.get("must_ban"), limit=15),
            rules_overlay=rules,
            llm_settings=_clean_llm_settings(raw.get("llm_settings")),
            updated_at=float(raw.get("updated_at") or time.time()),
        )

    def apply_patch(self, patch: dict[str, Any], pack: KnowledgePack | None = None) -> list[str]:
        """Apply a validated structured patch and return human-readable diff lines."""
        valid_variants = set(pack.variants_by_id.keys()) if pack else None
        valid_heroes = set(int(k) for k in pack.catalog.get("heroes", {}).keys()) if pack else None
        diff: list[str] = []

        if "preset" in patch and patch["preset"]:
            new_preset = str(patch["preset"])
            if pack is None or new_preset in pack.presets_by_id:
                if new_preset != self.preset:
                    label = pack.presets_by_id[new_preset]["name"] if pack else new_preset
                    diff.append(f"切换策略预设：{self.preset} → {label}")
                    self.preset = new_preset

        if "tolerance" in patch and patch["tolerance"] is not None:
            new_tol = _clamp_unit(patch["tolerance"], self.tolerance)
            if abs(new_tol - self.tolerance) >= 0.01:
                diff.append(f"调整容错/上限偏好：{self.tolerance:.2f} → {new_tol:.2f}")
                self.tolerance = new_tol

        for hid_str, cfg_patch in (patch.get("hero_updates") or {}).items():
            try:
                hid = int(hid_str)
            except (TypeError, ValueError):
                continue
            if valid_heroes is not None and hid not in valid_heroes:
                continue
            if not isinstance(cfg_patch, dict):
                continue
            current = self.heroes.get(str(hid)) or HeroConfig()
            name = pack.hero_name(hid) if pack else str(hid)
            if "tier" in cfg_patch and cfg_patch["tier"] in VALID_TIERS:
                new_tier = cfg_patch["tier"]
                if new_tier != current.tier:
                    diff.append(f"{name} 分级：{TIER_LABELS[current.tier]} → {TIER_LABELS[new_tier]}")
                    current.tier = new_tier
            if "star" in cfg_patch:
                try:
                    new_star = max(1, min(6, int(cfg_patch["star"])))
                except (TypeError, ValueError):
                    new_star = current.star
                if new_star != current.star:
                    diff.append(f"{name} 星级：{current.star}星 → {new_star}星")
                    current.star = new_star
            if "variants" in cfg_patch and isinstance(cfg_patch["variants"], list):
                new_vars = [
                    str(v)
                    for v in cfg_patch["variants"]
                    if valid_variants is None or str(v) in valid_variants
                ]
                new_vars = list(dict.fromkeys(new_vars))
                if new_vars != current.variants:
                    diff.append(f"{name} 质变配装更新：{', '.join(new_vars) or '无'}")
                    current.variants = new_vars
            if "note" in cfg_patch and isinstance(cfg_patch["note"], str):
                current.note = cfg_patch["note"][:200]
            self.heroes[str(hid)] = current

        for hid in _clean_int_list(patch.get("add_must_ban") or []):
            if valid_heroes is not None and hid not in valid_heroes:
                continue
            if hid not in self.must_ban:
                self.must_ban.append(hid)
                name = pack.hero_name(hid) if pack else str(hid)
                diff.append(f"加入必 Ban 红线：{name}")

        for hid in _clean_int_list(patch.get("remove_must_ban") or []):
            if hid in self.must_ban:
                self.must_ban.remove(hid)
                name = pack.hero_name(hid) if pack else str(hid)
                diff.append(f"移出必 Ban 红线：{name}")

        for idx, rule_raw in enumerate(patch.get("add_rules") or []):
            if len(self.rules_overlay) >= MAX_OVERLAY_RULES:
                break
            if not isinstance(rule_raw, dict):
                continue
            rule = OverlayRule.from_dict(rule_raw, index=len(self.rules_overlay) + idx)
            self.rules_overlay = [r for r in self.rules_overlay if r.id != rule.id]
            self.rules_overlay.append(rule)
            diff.append(
                f"新增条件规则 [{rule.id}]：{rule.description} (权重 {rule.effect.get('delta', 0.0):+.2f})"
            )

        remove_ids = {str(x) for x in patch.get("remove_rule_ids") or []}
        if remove_ids:
            kept = [r for r in self.rules_overlay if r.id not in remove_ids]
            removed_count = len(self.rules_overlay) - len(kept)
            if removed_count:
                self.rules_overlay = kept
                diff.append(f"移除 {removed_count} 条条件规则")

        if diff:
            self.updated_at = time.time()
        return diff


def make_default_profile(pack: KnowledgePack) -> UserProfile:
    """Create a realistic starter profile from the first anonymous sample draft."""
    sample = pack.sample_draft(0)
    own_box = [int(h) for h in sample["boxes"][sample["side"]]]
    heroes: dict[str, HeroConfig] = {}
    for hid in own_box:
        cfg = HeroConfig(tier="playable", star=6)
        if hid == 37:
            cfg.variants = ["dog_boots"]
            cfg.note = "默认穿鞋突进流，如实际带香水请切换。"
        elif hid == 99261:
            cfg.variants = ["butterfly_range_staff"]
            cfg.note = "默认异材长手流，如常规爆发请切换。"
        heroes[str(hid)] = cfg
    return UserProfile(
        profile_name="我的 S27 盒子",
        own_box=own_box,
        heroes=heroes,
        preset="balanced",
        tolerance=0.45,
        must_ban=[],
        rules_overlay=[],
        llm_settings=default_llm_settings(),
    )


class ProfileStore:
    """Atomic local profile persistence with automatic timestamped snapshots."""

    def __init__(self, data_dir: str | Path, pack: KnowledgePack):
        self.data_dir = Path(data_dir).resolve()
        self.pack = pack
        self.profile_path = self.data_dir / "user_profile.json"
        self.snapshots_dir = self.data_dir / "snapshots"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_write(self, path: Path, content: str) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)

    def load(self) -> UserProfile:
        if not self.profile_path.is_file():
            profile = make_default_profile(self.pack)
            self._atomic_write(self.profile_path, json.dumps(profile.as_dict(), ensure_ascii=False, indent=2) + "\n")
            return profile
        raw = json.loads(self.profile_path.read_text(encoding="utf-8"))
        return UserProfile.from_dict(raw, self.pack)

    def save(self, profile: UserProfile, *, snapshot_reason: str = "update") -> str | None:
        snap_id = None
        if self.profile_path.is_file():
            snap_id = self._create_snapshot(snapshot_reason)
        profile.updated_at = time.time()
        self._atomic_write(self.profile_path, json.dumps(profile.as_dict(), ensure_ascii=False, indent=2) + "\n")
        return snap_id

    def _create_snapshot(self, reason: str) -> str:
        safe_reason = re.sub(r"[^a-zA-Z0-9_\-]", "_", reason)[:24] or "auto"
        ts = time.strftime("%Y%m%d_%H%M%S")
        ms = int((time.time() % 1) * 1000)
        snap_id = f"{ts}_{ms:03d}_{safe_reason}"
        dest = self.snapshots_dir / f"{snap_id}.json"
        dest.write_text(self.profile_path.read_text(encoding="utf-8"), encoding="utf-8")
        # Retain newest 30 snapshots.
        snaps = sorted(self.snapshots_dir.glob("*.json"))
        for old in snaps[:-30]:
            try:
                old.unlink()
            except OSError:
                pass
        return snap_id

    def list_snapshots(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for path in sorted(self.snapshots_dir.glob("*.json"), reverse=True):
            items.append({"id": path.stem, "mtime": path.stat().st_mtime, "size": path.stat().st_size})
        return items

    def rollback(self, snapshot_id: str) -> UserProfile:
        safe_id = Path(snapshot_id).name
        target = (self.snapshots_dir / f"{safe_id}.json").resolve()
        if not target.is_relative_to(self.snapshots_dir) or not target.is_file():
            raise FileNotFoundError(f"Snapshot not found: {snapshot_id}")
        raw = json.loads(target.read_text(encoding="utf-8"))
        restored = UserProfile.from_dict(raw, self.pack)
        # Preserve existing API key if snapshot was created before user entered one.
        current = self.load()
        if not restored.llm_settings.get("api_key") and current.llm_settings.get("api_key"):
            restored.llm_settings["api_key"] = current.llm_settings["api_key"]
        self.save(restored, snapshot_reason="rollback")
        return restored
