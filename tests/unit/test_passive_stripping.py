"""
Unit tests for CompletenessChecker passive classification and power connector check.
"""
import sys
import os
import json
import pytest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.validators.completeness import CompletenessChecker
from kicad_agent.agents.strategic_engineer import ValidatorContext


def _make_ctx(catalog: dict, covered: set = None, power_nets: list = None,
              component_nets: dict = None) -> ValidatorContext:
    """Build a minimal ValidatorContext for completeness tests."""
    return ValidatorContext(
        all_refs              = set(catalog.keys()),
        all_net_names         = set(),
        normalized_net_map    = {},
        net_connectivity      = {},
        component_nets        = component_nets or {},
        component_catalog     = catalog,
        power_net_names       = power_nets or ["/VCC_3V3", "GND"],
        agent_coverage        = {},
        covered_refs          = covered or set(),
        uncoverable_refs      = set(),
        low_coverage_agents   = [],
        cited_refs            = [],
        cited_connectivity_claims = [],
        conflict_report       = {},
        iteration             = 1,
        all_real_agents       = [],
        prior_feedback_history = [],
        accumulated_must_cover = [],
        uncoverable           = [],
        ic_count              = 0,
        type_inference_rate   = 1.0,
    )


def test_resistor_prefix_auto_ok():
    """R12 with type 'resistor' → auto_ok (stripped from must_cover)."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx({"R12": {"value": "10k", "footprint": "0402", "component_type": "resistor"}})
    auto_ok, needs_llm = checker._classify_deterministic(["R12"], ctx)
    assert "R12" in auto_ok
    assert "R12" not in needs_llm


def test_ic_type_needs_llm():
    """U3 with type 'ic' → needs_llm (not auto_ok)."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx({"U3": {"value": "LM317", "footprint": "TO-220", "component_type": "ic"}})
    auto_ok, needs_llm = checker._classify_deterministic(["U3"], ctx)
    assert "U3" in needs_llm
    assert "U3" not in auto_ok


def test_ferrite_prefix_auto_ok():
    """FB2 with type 'ferrite' → auto_ok."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx({"FB2": {"value": "600Ω@100MHz", "footprint": "0603", "component_type": "ferrite"}})
    auto_ok, needs_llm = checker._classify_deterministic(["FB2"], ctx)
    assert "FB2" in auto_ok


def test_connector_touching_power_net_needs_llm():
    """J1 on power net → needs_llm (power connector is critical)."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx(
        {"J1": {"value": "CONN_2", "footprint": "JST-2", "component_type": "connector"}},
        component_nets={"J1": ["/VCC_3V3", "GND"]},
        power_nets=["/VCC_3V3", "GND"],
    )
    auto_ok, needs_llm = checker._classify_deterministic(["J1"], ctx)
    assert "J1" in needs_llm
    assert "J1" not in auto_ok


def test_connector_signal_only_auto_ok():
    """J5 with only signal nets → auto_ok."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx(
        {"J5": {"value": "CONN_4", "footprint": "JST-4", "component_type": "connector"}},
        component_nets={"J5": ["/SPI_CLK", "/SPI_MOSI"]},
        power_nets=["/VCC_3V3", "GND"],
    )
    auto_ok, needs_llm = checker._classify_deterministic(["J5"], ctx)
    assert "J5" in auto_ok
    assert "J5" not in needs_llm


def test_unknown_type_passive_prefix_auto_ok():
    """Unknown type but R* prefix → auto_ok fallback."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx({"R99": {"value": "???", "footprint": "0402", "component_type": "unknown"}})
    auto_ok, needs_llm = checker._classify_deterministic(["R99"], ctx)
    assert "R99" in auto_ok


def test_unknown_type_no_passive_prefix_needs_llm():
    """Unknown type, no passive prefix → needs_llm."""
    checker = CompletenessChecker(llm=MagicMock())
    ctx     = _make_ctx({"Q1": {"value": "2N3904", "footprint": "TO-92", "component_type": "unknown"}})
    auto_ok, needs_llm = checker._classify_deterministic(["Q1"], ctx)
    assert "Q1" in needs_llm


def test_connector_not_in_critical_types():
    """Assert guard: connector must not be in _CRITICAL_TYPES."""
    assert "connector" not in CompletenessChecker._CRITICAL_TYPES


def test_no_connector_in_critical_types_guard_fires():
    """If someone adds connector to _CRITICAL_TYPES, __init__ must raise AssertionError."""
    import copy
    original = CompletenessChecker._CRITICAL_TYPES
    try:
        CompletenessChecker._CRITICAL_TYPES = original | {"connector"}
        with pytest.raises(AssertionError):
            CompletenessChecker(llm=MagicMock())
    finally:
        CompletenessChecker._CRITICAL_TYPES = original
