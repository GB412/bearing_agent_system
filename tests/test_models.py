import math

import pytest
from pydantic import ValidationError

from bearing_agent_system.models import Cage, DesignBrief, Engineering, OptimizationSlot


def test_empty_brief_has_five_unlocked_optimization_slots():
    brief = DesignBrief()
    assert brief.schema_version == "DGBDesignBrief/v2"
    assert brief.bearing.type == "DGB"
    for field in ("Dw_mm", "Z", "Dpw_mm", "fi", "fo"):
        slot = getattr(brief.optimization_slots, field)
        assert slot.mode == "optimize"
        assert slot.value is None
        assert slot.bounds is None
    assert brief.solver_context.mode == -1
    assert brief.solver_context.profile_ref is None


@pytest.mark.parametrize("bad", [
    {"mode": "locked", "value": None},
    {"mode": "locked", "value": float("nan")},
    {"mode": "bounded", "bounds": (10, 10)},
    {"mode": "bounded", "bounds": (math.inf, 10)},
    {"mode": "optimize", "value": 5},
    {"mode": "locked", "value": True},
    {"mode": "bounded", "bounds": (True, 10)},
])
def test_invalid_slot_rejected(bad):
    with pytest.raises(ValidationError):
        OptimizationSlot.model_validate(bad)


def test_unknown_model_field_forbidden():
    with pytest.raises(ValidationError):
        DesignBrief.model_validate({"mystery": 1})
    with pytest.raises(ValidationError):
        DesignBrief.model_validate({"bearing": {"type": "ACBB"}})


def test_v2_rejects_unknown_nested_keys_and_old_schema_version():
    for key, value in (
        ("clearance", {"group": None}),
        ("fits", {"inner_ring": None}),
    ):
        with pytest.raises(ValidationError):
            Engineering.model_validate({key: value})
    with pytest.raises(ValidationError):
        Cage.model_validate({"type": None})
    with pytest.raises(ValidationError):
        DesignBrief.model_validate({"schema_version": "DGBDesignBrief/v1"})
