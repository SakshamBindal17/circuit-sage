"""
Unit tests for ValidatorContextBuilder — most critical pure-logic component.
"""
import sys
import os
import json
import tempfile
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.strategic_engineer import ValidatorContextBuilder


def _make_board(components: list, nets: list, power_net_names: list = None) -> dict:
    return {
        "components": components,
        "nets":       nets,
        "parser_metadata": {
            "power_net_names":    power_net_names or [],
            "type_inference_rate": 0.95,
        },
    }


def _make_memory(agent_results: dict = None) -> dict:
    return {
        "iteration":                0,
        "all_agent_results":        agent_results or {},
        "failed_agents":            {},
        "uncoverable_components":   [],
        "validator_feedback_history": [],
    }


@pytest.fixture
def tmp_builder(tmp_path):
    board = _make_board(
        components=[
            {"reference": "U1", "value": "MCU", "component_type": "ic",
             "footprint": "QFP-64", "pads": [
                {"net_name": "/VCC_3V3"}, {"net_name": "GND"},
             ]},
            {"reference": "C1", "value": "100nF", "component_type": "capacitor",
             "footprint": "0402", "pads": [
                {"net_name": "/VCC_3V3"}, {"net_name": "GND"},
             ]},
            {"reference": "R1", "value": "10k", "component_type": "resistor",
             "footprint": "0402", "pads": [
                {"net_name": "/SDA"}, {"net_name": "/VCC_3V3"},
             ]},
        ],
        nets=[
            {"name": "/VCC_3V3"}, {"name": "GND"}, {"name": "/SDA"},
        ],
        power_net_names=["/VCC_3V3", "GND"],
    )
    board_file = tmp_path / "parsed_board.json"
    board_file.write_text(json.dumps(board), encoding="utf-8")
    return ValidatorContextBuilder(str(tmp_path)), board


def test_cited_refs_from_structured_fields_only(tmp_builder):
    """cited_refs must contain only refs from issues[] and recommendations[] — not free text."""
    builder, _ = tmp_builder
    memory = _make_memory({
        "power_agent": {
            "status": "issue_found",
            "issues": [{"targets": [{"kind": "component", "ref": "U1"}], "issue": "...", "impact": "..."}],
            "recommendations": [{"targets": [{"kind": "component", "ref": "C1"}], "recommendation": "..."}],
            "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}, {"ref": "C1", "verdict": "finding"}],
            "chain_of_thought_reasoning": "U1 and C99 look bad (C99 should NOT be in cited_refs)",
        }
    })
    ctx = builder.build({}, memory)
    refs_cited = {t.get("ref") for _, t in ctx.cited_refs if t.get("ref")}
    assert "U1" in refs_cited
    assert "C1" in refs_cited
    assert "C99" not in refs_cited, "Free-text ref C99 must not appear in cited_refs"


def test_net_connectivity_contains_only_cited_nets(tmp_builder):
    """net_connectivity in context must only include nets cited by agents — not all board nets."""
    builder, _ = tmp_builder
    memory = _make_memory({
        "power_agent": {
            "status": "issue_found",
            "issues": [{"targets": [{"kind": "component", "ref": "U1"}], "issue": "...", "impact": "..."}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],
        }
    })
    ctx = builder.build({}, memory)
    # U1 is on /VCC_3V3 and GND — these should be in net_connectivity
    # /SDA is NOT cited — should NOT be in net_connectivity
    assert "/SDA" not in ctx.net_connectivity, \
        "Uncited net /SDA must not appear in filtered net_connectivity"


def test_net_normalization_resolves_alias(tmp_builder):
    """VCC3V3 alias should resolve to canonical /VCC_3V3 via normalized_net_map."""
    builder, _ = tmp_builder
    ctx = builder.build({}, _make_memory())
    # Normalize "VCC3V3" → should be in normalized_net_map
    from kicad_agent.agents.strategic_engineer import ValidatorContextBuilder
    normalized = ValidatorContextBuilder._normalize_net_name("VCC3V3")
    assert normalized in ctx.normalized_net_map, \
        f"Normalized 'vcc3v3' not found in normalized_net_map. Keys: {list(ctx.normalized_net_map.keys())[:10]}"


def test_covered_refs_is_union_of_components_analyzed(tmp_builder):
    """covered_refs must be the union of all agents' components_analyzed."""
    builder, _ = tmp_builder
    memory = _make_memory({
        "agent_a": {
            "status": "no_issue",
            "issues": [],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "U1", "verdict": "reviewed_clean"}, {"ref": "C1", "verdict": "reviewed_clean"}],
        },
        "agent_b": {
            "status": "issue_found",
            "issues": [{"targets": [{"kind": "component", "ref": "R1"}], "issue": "x", "impact": "y"}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "R1", "verdict": "finding"}],
        },
    })
    ctx = builder.build({}, memory)
    assert ctx.covered_refs == {"U1", "C1", "R1"}


def test_power_net_names_populated_from_metadata(tmp_builder):
    """power_net_names in context must come from parser_metadata."""
    builder, _ = tmp_builder
    ctx = builder.build({}, _make_memory())
    assert "/VCC_3V3" in ctx.power_net_names
    assert "GND" in ctx.power_net_names


def test_accumulated_must_cover_subtracts_covered_refs(tmp_builder):
    """accumulated_must_cover must programmatically subtract covered_refs to fix the carry-over bug."""
    builder, _ = tmp_builder
    memory = _make_memory({
        "focused_t1_agent": {
            "status": "no_issue",
            "issues": [],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "T1", "verdict": "reviewed_clean"}],
        }
    })
    # Add T1 and U1 to historical must_cover in validator_feedback_history
    memory["validator_feedback_history"] = [
        {"must_cover": ["T1", "U1"], "status": "needs_revision", "hallucinations": []}
    ]
    ctx = builder.build({}, memory)
    # T1 is covered by focused_t1_agent, so it must be subtracted
    # U1 is NOT covered, so it must remain in accumulated_must_cover
    assert "U1" in ctx.accumulated_must_cover
    assert "T1" not in ctx.accumulated_must_cover


def test_covered_refs_excludes_failed_agents(tmp_builder):
    """covered_refs must not include components analyzed by agents that failed in the current iteration."""
    builder, _ = tmp_builder
    memory = _make_memory({
        "focused_t1_agent": {
            "status": "no_issue",
            "issues": [],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "T1", "verdict": "reviewed_clean"}],
        }
    })
    # Mark focused_t1_agent as failed in the current iteration
    memory["failed_agents"] = {
        "focused_t1_agent": {"error": "Timeout", "iteration": 1}
    }
    ctx = builder.build({}, memory)
    # T1 must not be covered since the agent failed
    assert "T1" not in ctx.covered_refs


def test_covered_refs_enforces_trust_citation_on_focused_agents(tmp_builder):
    """covered_refs must enforce that a focused agent cites the target component if status is not clean."""
    builder, _ = tmp_builder
    memory = _make_memory({
        # Case A: focused_t1_agent claims to cover T1, has status issue_found, but does not cite T1 -> rejected!
        "focused_t1_agent": {
            "status": "issue_found",
            "issues": [{"targets": [{"kind": "component", "ref": "U1"}], "issue": "Other", "impact": "..."}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "T1", "verdict": "finding"}],
        },
        # Case B: focused_u1_agent claims to cover U1, has status issue_found, and cites U1 -> accepted!
        "focused_u1_agent": {
            "status": "issue_found",
            "issues": [{"targets": [{"kind": "component", "ref": "U1"}], "issue": "Supply short", "impact": "..."}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],
        }
    })
    ctx = builder.build({}, memory)
    assert "T1" not in ctx.covered_refs
    assert "U1" in ctx.covered_refs
