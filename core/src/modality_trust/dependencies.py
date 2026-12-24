"""Advisory dependency planning for trusted applications using the v2 conjunction.

The planner does not verify evidence, observe physical context or authorize a
receipt. Its inputs must be complete, trusted context revision snapshots.
"""

from dataclasses import dataclass

from .crypto import identifier, integer

SLOTS = ("sight", "tactile")


@dataclass(frozen=True)
class ReacquisitionPlan:
    cancel: bool
    refresh: tuple[str, ...]
    reason: str


@dataclass(frozen=True, init=False)
class DependencyPolicy:
    """Immutable direct dependencies of both slots and of the whole interaction."""

    sight: frozenset[str]
    tactile: frozenset[str]
    interaction: frozenset[str]

    def __init__(self, *, sight, tactile, interaction):
        for name, values in (("sight", sight), ("tactile", tactile), ("interaction", interaction)):
            if type(values) not in (tuple, list, set, frozenset) or not 1 <= len(values) <= 64:
                raise ValueError("each dependency group requires 1–64 explicit keys")
            keys = frozenset(identifier(value) for value in values)
            if len(keys) != len(values):
                raise ValueError("duplicate dependency")
            object.__setattr__(self, name, keys)
        if len(self.keys) > 64:
            raise ValueError("too many dependency keys")

    @property
    def keys(self) -> frozenset[str]:
        return self.sight | self.tactile | self.interaction

    def _snapshot(self, revisions: dict) -> dict:
        if type(revisions) is not dict or len(revisions) != len(self.keys):
            raise ValueError("incomplete context snapshot")
        snapshot = dict(revisions)
        if set(snapshot) != self.keys:
            raise ValueError("unknown or missing context dependency")
        for value in snapshot.values():
            integer(value)
        return snapshot

    def plan(self, previous: dict, current: dict) -> ReacquisitionPlan:
        """Compare two complete monotonic revision snapshots under one fixed policy.

        Unknown, missing, malformed or regressed revisions require cancellation,
        not selective reuse. A whole-interaction dependency takes precedence
        over per-slot dependencies. An unchanged slot must still be verified.
        """
        try:
            before, after = self._snapshot(previous), self._snapshot(current)
        except ValueError:
            return ReacquisitionPlan(True, (), "unknown-context")
        if any(after[key] < before[key] for key in self.keys):
            return ReacquisitionPlan(True, (), "revision-regressed")
        changed = {key for key in self.keys if before[key] != after[key]}
        if changed & self.interaction:
            return ReacquisitionPlan(True, (), "interaction-context-changed")
        refresh = tuple(slot for slot in SLOTS if changed & getattr(self, slot))
        return ReacquisitionPlan(False, refresh, "dependencies-changed" if refresh else "unchanged")
