"""Optional BYOK OpenAI-compatible LLM calibrator plugin.

Strict design guardrails:
1. Never required: if no API key (and not localhost), all functions return disabled cleanly.
2. Ground-Truth injection: only sends the user's 15-hero summary + original tactical
   notes from the local open knowledge pack.
3. Strict schema validation: clamps every numeric delta to [-2.0, +2.0], rejects
   unknown hero IDs, variant IDs, and tier values, and always produces a readable Diff.
4. Low-latency live commentary: hard 4s timeout, silently returns None on error/timeout.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

from .knowledge import KnowledgePack
from .profile import DELTA_LIMIT, MAX_OVERLAY_RULES, TIER_LABELS, VALID_TIERS, UserProfile


def _extract_json(text: str) -> dict[str, Any] | list[Any]:
    raw = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", raw, flags=re.DOTALL)
    if fence:
        raw = fence.group(1).strip()
    return json.loads(raw)


def build_ground_truth_context(profile: UserProfile, pack: KnowledgePack) -> str:
    """Summarize only the user's 15 heroes and their exact pack tactical notes."""
    lines = [
        "以下是本地开源知识包的权威机制摘要（严禁编造未出现的装备或技能效果）：",
        f"- 当前策略预设：{profile.preset}；容错滑块：{profile.tolerance:.2f}（0=稳健容错，1=极限上限）",
        f"- 当前必 Ban 红线：{[pack.hero_name(h) for h in profile.must_ban] or '无'}",
        "- 我方 15 人盒子：",
    ]
    for hid in profile.own_box:
        cfg = profile.hero_config(hid)
        hname = pack.hero_name(hid)
        vnotes = []
        for vid in cfg.variants:
            spec = pack.variants_by_id.get(vid)
            if spec:
                vnotes.append(f"{spec['label']}（{spec['tactical_note']}）")
        vtxt = "；".join(vnotes) if vnotes else "默认未指定质变件"
        note = f"；备注：{cfg.note}" if cfg.note else ""
        lines.append(f"  * ID={hid} {hname} | {cfg.star}星 | 分级={cfg.tier}({TIER_LABELS[cfg.tier]}) | {vtxt}{note}")
    return "\n".join(lines)


def _chat_completion(
    profile: UserProfile,
    messages: list[dict[str, str]],
    *,
    timeout: float = 20.0,
    temperature: float = 0.2,
    max_tokens: int = 900,
) -> str:
    if not profile.llm_enabled():
        raise RuntimeError("LLM 未配置")
    cfg = profile.llm_settings
    base_url = str(cfg.get("base_url") or "https://api.openai.com/v1").rstrip("/")
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload = {
        "model": str(cfg.get("model") or "gpt-4o-mini"),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {"Content-Type": "application/json"}
    key = str(cfg.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"])


def sanitize_patch(raw_patch: dict[str, Any], profile: UserProfile, pack: KnowledgePack) -> tuple[dict[str, Any], list[str]]:
    """Validate and clamp an LLM-proposed profile patch against strict schema rules."""
    valid_heroes = {int(k) for k in pack.catalog.get("heroes", {}).keys()}
    valid_variants = set(pack.variants_by_id.keys())
    clean: dict[str, Any] = {}
    summary: list[str] = []

    if isinstance(raw_patch.get("preset"), str) and raw_patch["preset"] in pack.presets_by_id:
        clean["preset"] = raw_patch["preset"]
        summary.append(f"建议切换预设为：{pack.presets_by_id[clean['preset']]['name']}")

    if raw_patch.get("tolerance") is not None:
        try:
            tol = max(0.0, min(1.0, round(float(raw_patch["tolerance"]), 2)))
            clean["tolerance"] = tol
            summary.append(f"建议调整容错滑块为：{tol:.2f}")
        except (TypeError, ValueError):
            pass

    hero_updates: dict[str, dict[str, Any]] = {}
    raw_hu = raw_patch.get("hero_updates")
    if isinstance(raw_hu, dict):
        for k, v in raw_hu.items():
            try:
                hid = int(k)
            except (TypeError, ValueError):
                continue
            if hid not in valid_heroes or not isinstance(v, dict):
                continue
            entry: dict[str, Any] = {}
            if v.get("tier") in VALID_TIERS:
                entry["tier"] = v["tier"]
                summary.append(f"{pack.hero_name(hid)} → {TIER_LABELS[v['tier']]}")
            if "star" in v:
                try:
                    entry["star"] = max(1, min(6, int(v["star"])))
                except (TypeError, ValueError):
                    pass
            if isinstance(v.get("variants"), list):
                vs = [str(x) for x in v["variants"] if str(x) in valid_variants]
                entry["variants"] = list(dict.fromkeys(vs))
                summary.append(f"{pack.hero_name(hid)} 配装 → {', '.join(vs) or '无'}")
            if isinstance(v.get("note"), str):
                entry["note"] = v["note"][:160]
            if entry:
                hero_updates[str(hid)] = entry
    if hero_updates:
        clean["hero_updates"] = hero_updates

    for list_key, label in (("add_must_ban", "加入必 Ban"), ("remove_must_ban", "移出必 Ban")):
        items = []
        for x in raw_patch.get(list_key) or []:
            try:
                hid = int(x)
            except (TypeError, ValueError):
                continue
            if hid in valid_heroes and hid not in items:
                items.append(hid)
                summary.append(f"{label}：{pack.hero_name(hid)}")
        if items:
            clean[list_key] = items

    add_rules = []
    for idx, r in enumerate((raw_patch.get("add_rules") or [])[:5]):
        if not isinstance(r, dict):
            continue
        when_raw = r.get("when") if isinstance(r.get("when"), dict) else {}
        when: dict[str, Any] = {}
        for hkey in ("own_has_heroes", "own_lacks_heroes", "enemy_has_heroes"):
            if isinstance(when_raw.get(hkey), list):
                hids = []
                for x in when_raw[hkey]:
                    try:
                        hid = int(x)
                    except (TypeError, ValueError):
                        continue
                    if hid in valid_heroes:
                        hids.append(hid)
                if hids:
                    when[hkey] = hids[:5]
        for tkey in ("own_has_tags", "enemy_has_tags"):
            if isinstance(when_raw.get(tkey), list):
                tags = [str(t) for t in when_raw[tkey] if str(t) in pack.tag_labels]
                if tags:
                    when[tkey] = tags[:4]
        eff_raw = r.get("effect") if isinstance(r.get("effect"), dict) else {}
        try:
            delta = float(eff_raw.get("delta", 0.0))
        except (TypeError, ValueError):
            delta = 0.0
        delta = max(-DELTA_LIMIT, min(DELTA_LIMIT, round(delta, 2)))
        if when and abs(delta) >= 0.05:
            desc = str(r.get("description") or "AI 校准规则")[:120]
            add_rules.append(
                {
                    "id": str(r.get("id") or f"llm_rule_{idx + 1}")[:40],
                    "description": desc,
                    "when": when,
                    "effect": {"delta": delta, "reason": "AI 校准生成"},
                    "source": "llm",
                }
            )
            summary.append(f"新增规则：{desc} ({delta:+.2f})")
    if add_rules and len(profile.rules_overlay) < MAX_OVERLAY_RULES:
        clean["add_rules"] = add_rules

    return clean, summary


def generate_checkup_questions(profile: UserProfile, pack: KnowledgePack) -> dict[str, Any]:
    """Generate 3-5 targeted box checkup questions focusing on ambiguities."""
    if not profile.llm_enabled():
        return {"disabled": True, "reason": "未配置大模型 API Key，仍可正常使用纯本地模式。"}
    context = build_ground_truth_context(profile, pack)
    system = (
        "你是巅峰竞技场 BP 策略校准教练。仅根据给定的本地机制摘要，找出用户盒子中 3 到 5 个最容易产生策略歧义的点"
        "（例如：低星/骗 Ban 假核、异材长手缺爆发搭档、狗穿鞋与香水定位冲突、天女头是否早保）。"
        "只输出严格 JSON：{\"questions\":[{\"id\":\"q1\",\"question\":\"...\",\"options\":[\"选项A\",\"选项B\",\"选项C\"]}]}"
    )
    content = _chat_completion(
        profile,
        [{"role": "system", "content": system}, {"role": "user", "content": context}],
        timeout=25.0,
    )
    parsed = _extract_json(content)
    questions = parsed.get("questions") if isinstance(parsed, dict) else []
    cleaned = []
    for idx, q in enumerate((questions or [])[:5]):
        if isinstance(q, dict) and q.get("question"):
            cleaned.append(
                {
                    "id": str(q.get("id") or f"q{idx + 1}"),
                    "question": str(q["question"])[:180],
                    "options": [str(o)[:60] for o in (q.get("options") or [])[:4]],
                }
            )
    return {"disabled": False, "questions": cleaned}


def compile_feedback_to_patch(
    feedback_text: str,
    profile: UserProfile,
    pack: KnowledgePack,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile natural-language user preference feedback into a strict validated JSON patch."""
    if not profile.llm_enabled():
        return {"disabled": True, "reason": "未配置大模型 API Key，仍可直接在本地拖拽/勾选修改。"}
    gt = build_ground_truth_context(profile, pack)
    extra = f"\n额外上下文：{json.dumps(context, ensure_ascii=False)[:600]}" if context else ""
    valid_variants = ", ".join(pack.variants_by_id.keys())
    valid_presets = ", ".join(pack.presets_by_id.keys())
    valid_tags = ", ".join(pack.tag_labels.keys())
    system = (
        "你是 BP 策略编译器。把用户的大白话需求翻译成严格受限的 JSON 补丁。"
        f"可用 preset：{valid_presets}。可用 tier：core, playable, fallback, pure_bait。"
        f"可用 variants：{valid_variants}。可用 tags：{valid_tags}。"
        f"规则 delta 必须在 [{-DELTA_LIMIT}, {DELTA_LIMIT}] 之间。"
        "严禁编造不存在的英雄 ID 或机制。只输出 JSON 对象："
        "{\"preset\":可选,\"tolerance\":可选0~1,\"hero_updates\":{\"英雄ID\":{\"tier\":...,\"star\":...,\"variants\":[...],\"note\":...}},"
        "\"add_must_ban\":[英雄ID],\"remove_must_ban\":[英雄ID],"
        "\"add_rules\":[{\"id\":\"...\",\"description\":\"...\",\"when\":{\"own_has_heroes\":[],\"enemy_has_heroes\":[],\"enemy_has_tags\":[],\"own_has_tags\":[]},\"effect\":{\"delta\":0.8}}]}"
    )
    content = _chat_completion(
        profile,
        [{"role": "system", "content": system}, {"role": "user", "content": f"{gt}{extra}\n\n用户反馈：{feedback_text}"}],
        timeout=25.0,
    )
    raw = _extract_json(content)
    if not isinstance(raw, dict):
        raise ValueError("LLM 未返回有效的 JSON 补丁对象")
    patch, diff_summary = sanitize_patch(raw, profile, pack)
    return {"disabled": False, "patch": patch, "diff_summary": diff_summary}


def analyze_post_match(
    draft_history: list[list[int]],
    won: bool,
    user_note: str,
    profile: UserProfile,
    pack: KnowledgePack,
) -> dict[str, Any]:
    """Turn a brief post-match comment + draft sequence into a candidate overlay rule patch."""
    history_text = [
        f"第{idx + 1}手: {[pack.hero_name(h) for h in step]}"
        for idx, step in enumerate(draft_history or [])
    ]
    ctx = {"won": bool(won), "draft_steps": history_text}
    return compile_feedback_to_patch(
        f"赛后复盘（本局{'胜利' if won else '失利'}）：{user_note}",
        profile,
        pack,
        context=ctx,
    )


def comment_on_top3(
    bp_state: dict[str, Any],
    solve_result: dict[str, Any],
    profile: UserProfile,
    pack: KnowledgePack,
) -> dict[str, Any]:
    """Optional short live commentary (hard 4s timeout, graceful fallback on failure)."""
    if not profile.llm_enabled():
        return {"disabled": True, "comment": None}
    scenarios = (solve_result.get("scenarios") or [])[:3]
    brief = [
        {
            "rank": i + 1,
            "action": (sc.get("current") or {}).get("action"),
            "heroes": (sc.get("current") or {}).get("names"),
            "score": sc.get("score_personalized"),
            "reasons": sc.get("reasons"),
        }
        for i, sc in enumerate(scenarios)
    ]
    system = "你是简洁冷静的巅峰 BP 解说。用不超过 2 句中文总结 Top-3 推荐的取舍关键，不要编造未给出的机制。"
    user = f"地图：{pack.map_name(int(bp_state.get('map', 0)))}；第 {solve_result.get('sequence')} 手；候选：{json.dumps(brief, ensure_ascii=False)}"
    try:
        comment = _chat_completion(
            profile,
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            timeout=4.0,
            max_tokens=180,
        )
        return {"disabled": False, "comment": comment.strip()}
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError, RuntimeError, OSError):
        return {"disabled": False, "comment": None, "fallback": True}
