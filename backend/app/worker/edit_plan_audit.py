"""Canonical audit projection for validated Office edit plans."""

from __future__ import annotations

import hashlib
import json


def canonical_plan_json(plan: dict[str, object]) -> str:
    return json.dumps(
        plan,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def plan_digest(plan: dict[str, object]) -> str:
    return hashlib.sha256(canonical_plan_json(plan).encode("utf-8")).hexdigest()


def edit_plan_audit(plan: dict[str, object] | None) -> dict[str, object]:
    if plan is None:
        return {}
    return {
        "plan": plan,
        "plan_sha256": plan_digest(plan),
    }
