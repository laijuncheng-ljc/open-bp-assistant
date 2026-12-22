"""Bitmask BP draft state, step-history validation, and legal transitions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from itertools import combinations
from typing import Any, Mapping, Sequence

from .rules import BP_RULES, BPRule, rule_for_sequence

SLOT_STRIDE = 16


@dataclass(frozen=True, slots=True)
class BPState:
    sequence: int = 1
    picked_0: int = 0
    banned_0: int = 0
    picked_1: int = 0
    banned_1: int = 0
    box_hash: str = ""
    context_hash: str = ""

    @property
    def complete(self) -> bool:
        return self.sequence > len(BP_RULES)


@dataclass(frozen=True, slots=True)
class BPAction:
    sequence: int
    active_side: int
    target_side: int
    action_type: str
    slot_mask: int
    slot_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class BPValidationResult:
    valid: bool
    complete: bool
    state: BPState
    valid_prefix_length: int
    issues: tuple[dict[str, Any], ...]

    @property
    def next_rule(self) -> BPRule | None:
        if not self.valid or self.complete:
            return None
        return rule_for_sequence(self.state.sequence)

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "complete": self.complete,
            "sequence": min(self.state.sequence, len(BP_RULES)),
            "valid_prefix_length": self.valid_prefix_length,
            "state": asdict(self.state),
            "next_rule": self.next_rule.as_dict() if self.next_rule else None,
            "issues": list(self.issues),
        }


def slot_side_and_bit(slot_id: int) -> tuple[int, int]:
    slot_id = int(slot_id)
    if 0 <= slot_id < 15:
        return 0, 1 << slot_id
    if SLOT_STRIDE <= slot_id < SLOT_STRIDE + 15:
        return 1, 1 << (slot_id - SLOT_STRIDE)
    raise ValueError(f"Slot ID is outside the two 15-hero BP rosters: {slot_id}")


def _roster_slot_ids(rosters: Mapping[Any, Sequence[Mapping[str, Any]]] | None) -> dict[int, set[int]]:
    if not rosters:
        return {0: set(range(15)), 1: set(range(SLOT_STRIDE, SLOT_STRIDE + 15))}
    result: dict[int, set[int]] = {0: set(), 1: set()}
    for side in (0, 1):
        rows = rosters.get(side) or rosters.get(str(side)) or []
        first = side * SLOT_STRIDE
        for idx, entry in enumerate(rows):
            result[side].add(int(entry.get("slot_id", first + idx)))
    return result


def _issue(sequence: int, code: str, message: str) -> dict[str, Any]:
    return {"sequence": sequence, "code": code, "message": message}


def validate_action_history(
    steps: Sequence[Mapping[str, Any]],
    rosters: Mapping[Any, Sequence[Mapping[str, Any]]] | None = None,
) -> BPValidationResult:
    """Validate every draft step against the canonical 20-step Peak Arena BP schedule."""
    issues: list[dict[str, Any]] = []
    state = BPState()
    valid_prefix_length = 0
    roster_ids = _roster_slot_ids(rosters)
    used_slot_ids: set[int] = set()

    if len(steps) > len(BP_RULES):
        issues.append(_issue(len(BP_RULES) + 1, "too_many_steps", "Observed more than 20 BP steps."))

    for index, step in enumerate(steps[: len(BP_RULES)], start=1):
        if issues:
            break
        rule = rule_for_sequence(index)
        step_issues_before = len(issues)
        reported_sequence = step.get("sequence")
        if reported_sequence is not None and int(reported_sequence) != index:
            issues.append(
                _issue(index, "sequence_mismatch", f"Sequence {reported_sequence} does not match expected step {index}.")
            )

        active_side = int(step.get("side", -1))
        if active_side != rule.active_side:
            issues.append(
                _issue(index, "active_side_mismatch", f"Step {index} must be performed by side {rule.active_side}, got {active_side}.")
            )

        action_name = step.get("action")
        action_code = step.get("action_code")
        if action_name is not None and str(action_name) != rule.action_type:
            issues.append(
                _issue(index, "action_type_mismatch", f"Step {index} must be {rule.action_type}, got {action_name}.")
            )
        elif action_code is not None and int(action_code) != rule.action_code:
            issues.append(
                _issue(index, "action_type_mismatch", f"Step {index} must be {rule.action_type}, got code {action_code}.")
            )

        slot_ids = tuple(int(value) for value in step.get("slot_ids") or [])
        skipped_ban = rule.action_type == "Ban" and not slot_ids
        if len(slot_ids) != rule.target_count and not skipped_ban:
            issues.append(
                _issue(index, "target_count_mismatch", f"Step {index} requires {rule.target_count} slot(s), got {len(slot_ids)}.")
            )
        if len(set(slot_ids)) != len(slot_ids):
            issues.append(_issue(index, "duplicate_slot_in_step", f"Step {index} contains the same slot more than once."))

        action_mask = 0
        slots_valid = True
        for slot_id in slot_ids:
            try:
                slot_side, bit = slot_side_and_bit(slot_id)
            except ValueError as error:
                issues.append(_issue(index, "slot_out_of_range", str(error)))
                slots_valid = False
                continue
            if slot_side != rule.target_side:
                issues.append(
                    _issue(index, "target_side_mismatch", f"Step {index} targets side {rule.target_side}, got slot {slot_id}.")
                )
                slots_valid = False
            if slot_id not in roster_ids[slot_side]:
                issues.append(_issue(index, "slot_not_in_roster", f"Slot {slot_id} is not in side {slot_side}'s roster."))
                slots_valid = False
            if slot_id in used_slot_ids:
                issues.append(_issue(index, "slot_reused", f"Slot {slot_id} was already picked or banned earlier."))
                slots_valid = False
            action_mask |= bit

        if len(issues) != step_issues_before or not slots_valid:
            continue

        if skipped_ban:
            state = BPState(
                sequence=state.sequence + 1,
                picked_0=state.picked_0,
                banned_0=state.banned_0,
                picked_1=state.picked_1,
                banned_1=state.banned_1,
                box_hash=state.box_hash,
                context_hash=state.context_hash,
            )
        else:
            action = BPAction(
                sequence=index,
                active_side=rule.active_side,
                target_side=rule.target_side,
                action_type=rule.action_type,
                slot_mask=action_mask,
                slot_ids=slot_ids,
            )
            state = apply_action(state, action)
        used_slot_ids.update(slot_ids)
        valid_prefix_length = index

    if issues:
        return BPValidationResult(False, False, state, valid_prefix_length, tuple(issues))

    complete = len(steps) == len(BP_RULES)
    if complete and (state.picked_0.bit_count() != 5 or state.picked_1.bit_count() != 5):
        issues.append(_issue(20, "final_pick_count_mismatch", "A complete BP must leave both sides with exactly five picks."))
        return BPValidationResult(False, False, state, valid_prefix_length, tuple(issues))
    return BPValidationResult(True, complete, state, valid_prefix_length, ())


def available_slot_ids(state: BPState, side: int, roster_slot_ids: Sequence[int]) -> tuple[int, ...]:
    unavailable = (state.picked_0 | state.banned_0) if side == 0 else (state.picked_1 | state.banned_1)
    result = []
    for slot_id in roster_slot_ids:
        slot_side, bit = slot_side_and_bit(slot_id)
        if slot_side == side and not unavailable & bit:
            result.append(int(slot_id))
    return tuple(sorted(result))


def legal_actions(state: BPState, rosters: Mapping[Any, Sequence[Mapping[str, Any]]]) -> tuple[BPAction, ...]:
    if state.complete:
        return ()
    rule = rule_for_sequence(state.sequence)
    roster_ids = _roster_slot_ids(rosters)[rule.target_side]
    available = available_slot_ids(state, rule.target_side, tuple(roster_ids))
    return tuple(
        BPAction(
            sequence=rule.sequence,
            active_side=rule.active_side,
            target_side=rule.target_side,
            action_type=rule.action_type,
            slot_mask=sum(slot_side_and_bit(slot_id)[1] for slot_id in slot_ids),
            slot_ids=tuple(slot_ids),
        )
        for slot_ids in combinations(available, rule.target_count)
    )


def apply_action(state: BPState, action: BPAction) -> BPState:
    if state.complete:
        raise ValueError("Cannot apply an action to a completed BP state.")
    rule = rule_for_sequence(state.sequence)
    if (
        action.sequence != rule.sequence
        or action.active_side != rule.active_side
        or action.target_side != rule.target_side
        or action.action_type != rule.action_type
        or len(action.slot_ids) != rule.target_count
    ):
        raise ValueError(f"Action does not match BP rule for sequence {state.sequence}.")
    if action.target_side == 0:
        if action.slot_mask & (state.picked_0 | state.banned_0):
            raise ValueError("Action reuses an unavailable side-0 slot.")
        return BPState(
            sequence=state.sequence + 1,
            picked_0=state.picked_0 | action.slot_mask if action.action_type == "Pick" else state.picked_0,
            banned_0=state.banned_0 | action.slot_mask if action.action_type == "Ban" else state.banned_0,
            picked_1=state.picked_1,
            banned_1=state.banned_1,
            box_hash=state.box_hash,
            context_hash=state.context_hash,
        )
    if action.slot_mask & (state.picked_1 | state.banned_1):
        raise ValueError("Action reuses an unavailable side-1 slot.")
    return BPState(
        sequence=state.sequence + 1,
        picked_0=state.picked_0,
        banned_0=state.banned_0,
        picked_1=state.picked_1 | action.slot_mask if action.action_type == "Pick" else state.picked_1,
        banned_1=state.banned_1 | action.slot_mask if action.action_type == "Ban" else state.banned_1,
        box_hash=state.box_hash,
        context_hash=state.context_hash,
    )
