"""Single source of truth for the standard 20-step Peak Arena BP flow."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal


ActionType = Literal["Ban", "Pick"]


@dataclass(frozen=True, slots=True)
class BPRule:
    sequence: int
    active_side: int
    action_type: ActionType
    target_side: int
    target_count: int

    @property
    def action_code(self) -> int:
        return 0 if self.action_type == "Ban" else 1

    def as_dict(self) -> dict[str, int | str]:
        return asdict(self)


BP_RULES: tuple[BPRule, ...] = (
    BPRule(1, 1, "Ban", 0, 1),
    BPRule(2, 0, "Ban", 1, 1),
    BPRule(3, 0, "Pick", 0, 1),
    BPRule(4, 1, "Ban", 0, 2),
    BPRule(5, 1, "Pick", 1, 1),
    BPRule(6, 0, "Ban", 1, 2),
    BPRule(7, 0, "Pick", 0, 1),
    BPRule(8, 1, "Ban", 0, 2),
    BPRule(9, 1, "Pick", 1, 1),
    BPRule(10, 0, "Ban", 1, 2),
    BPRule(11, 0, "Pick", 0, 1),
    BPRule(12, 1, "Ban", 0, 2),
    BPRule(13, 1, "Pick", 1, 1),
    BPRule(14, 0, "Ban", 1, 2),
    BPRule(15, 0, "Pick", 0, 1),
    BPRule(16, 1, "Ban", 0, 2),
    BPRule(17, 1, "Pick", 1, 1),
    BPRule(18, 0, "Ban", 1, 2),
    BPRule(19, 0, "Pick", 0, 1),
    BPRule(20, 1, "Pick", 1, 1),
)


def rule_for_sequence(sequence: int) -> BPRule:
    if not 1 <= int(sequence) <= len(BP_RULES):
        raise ValueError(f"BP sequence must be between 1 and {len(BP_RULES)}: {sequence}")
    return BP_RULES[int(sequence) - 1]


def phase_for_sequence(sequence: int) -> str:
    sequence = int(sequence)
    if sequence <= 6:
        return "opening"
    if sequence <= 12:
        return "middle"
    if sequence <= 18:
        return "late"
    return "closing"
