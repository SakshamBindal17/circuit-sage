"""
Unit tests for DynamicAgentEngine._validate_agent_output() and coverage rules.
"""
import sys
import os
import json
import pytest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.dynamic_engine import DynamicAgentEngine


def _make_engine(tmp_path) -> DynamicAgentEngine:
    manifest = {
        "dynamic_agents_to_spawn": [
            {
                "agent_name": "power_agent",
                "context_requests": [
                    {"kind": "component", "ref": "U1"},
                    {"kind": "component", "ref": "U2"},
                    {"kind": "domain", "ref": "power_nets"}
                ],
            }
        ]
    }
    (tmp_path / "agent_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "agent_reports").mkdir(exist_ok=True)
    parsed = {"components": [], "nets": []}
    (tmp_path / "parsed_board.json").write_text(json.dumps(parsed), encoding="utf-8")

    engine = DynamicAgentEngine(
        run_dir=str(tmp_path),
        parsed_data=parsed,
        manifest_path=str(tmp_path / "agent_manifest.json"),
        model_name="openai/test-model",
    )
    return engine


def _make_agent_def(chunks=None):
    if chunks is None:
        chunks = [{"kind": "component", "ref": "U1"}, {"kind": "component", "ref": "U2"}]
    return {
        "agent_name": "power_agent",
        "context_requests": chunks,
    }


def test_empty_per_ref_verdicts_returns_retry_code(tmp_path):
    """Empty per_ref_verdicts -> RETRY_EMPTY_COVERAGE warning code."""
    engine = _make_engine(tmp_path)
    result = {"status": "no_issue", "issues": [], "per_ref_verdicts": []}
    _, warning = engine._validate_agent_output("power_agent", result, _make_agent_def())
    assert warning == "RETRY_EMPTY_COVERAGE"


def test_full_coverage_no_warning(tmp_path):
    """Agent covers both scope refs → no warning."""
    engine = _make_engine(tmp_path)
    result = {
        "status": "no_issue",
        "issues": [],
        "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}, {"ref": "U2", "verdict": "finding"}],
    }
    _, warning = engine._validate_agent_output("power_agent", result, _make_agent_def())
    assert warning is None


def test_low_coverage_clean_returns_warning(tmp_path):
    """Agent covers only 1 of 4 scope refs AND status=no_issue → LOW_COVERAGE_CLEAN."""
    engine  = _make_engine(tmp_path)
    agent_def = _make_agent_def(
        chunks=[
            {"kind": "component", "ref": "U1"},
            {"kind": "component", "ref": "U2"},
            {"kind": "component", "ref": "U3"},
            {"kind": "component", "ref": "U4"}
        ]
    )
    result = {
        "status": "no_issue",
        "issues": [],
        "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],  # only 25% of scope (< 50%)
    }
    _, warning = engine._validate_agent_output("power_agent", result, agent_def)
    assert warning == "LOW_COVERAGE_CLEAN"


def test_low_coverage_with_issues_no_warning(tmp_path):
    """Low coverage BUT agent found issues → do NOT flag LOW_COVERAGE_CLEAN."""
    engine  = _make_engine(tmp_path)
    agent_def = _make_agent_def(
        chunks=[
            {"kind": "component", "ref": "U1"},
            {"kind": "component", "ref": "U2"},
            {"kind": "component", "ref": "U3"},
            {"kind": "component", "ref": "U4"}
        ]
    )
    result = {
        "status": "issue_found",
        "issues": [{"targets": [{"kind": "component", "ref": "U1"}], "issue": "short", "impact": "damage"}],
        "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],
    }
    _, warning = engine._validate_agent_output("power_agent", result, agent_def)
    assert warning != "LOW_COVERAGE_CLEAN"


def test_low_coverage_clean_sets_coverage_warning_field(tmp_path):
    """LOW_COVERAGE_CLEAN result dict must have coverage_warning field set."""
    engine  = _make_engine(tmp_path)
    agent_def = _make_agent_def(
        chunks=[
            {"kind": "component", "ref": "U1"},
            {"kind": "component", "ref": "U2"},
            {"kind": "component", "ref": "U3"},
            {"kind": "component", "ref": "U4"}
        ]
    )
    result = {
        "status": "no_issue",
        "issues": [],
        "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],
    }
    updated_result, warning = engine._validate_agent_output("power_agent", result, agent_def)
    assert warning == "LOW_COVERAGE_CLEAN"
    assert updated_result.get("coverage_warning") == "LOW_COVERAGE_CLEAN"


def test_scope_refs_extracted_from_component_chunks(tmp_path):
    """_get_agent_scope_refs returns refs from component_* chunks only."""
    engine = _make_engine(tmp_path)
    agent_def = {
        "agent_name": "power_agent",
        "context_requests": [
            {"kind": "component", "ref": "U1"},
            {"kind": "component", "ref": "C3"},
            {"kind": "domain", "ref": "power_nets"},
            {"kind": "domain", "ref": "nets"}
        ],
    }
    scope = engine._get_agent_scope_refs(agent_def)
    assert scope == {"U1", "C3"}
    assert "power_nets" not in scope
    assert "nets" not in scope


def test_exactly_50_percent_coverage_not_flagged(tmp_path):
    """Boundary: coverage == 50% exactly should NOT trigger LOW_COVERAGE_CLEAN
    (condition is strictly < 0.5 * scope_size)."""
    engine  = _make_engine(tmp_path)
    agent_def = _make_agent_def(
        chunks=[{"kind": "component", "ref": "U1"}, {"kind": "component", "ref": "U2"}]  # scope_size=2
    )
    result = {
        "status": "no_issue",
        "issues": [],
        "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],  # 1 of 2 = exactly 50%
    }
    _, warning = engine._validate_agent_output("power_agent", result, agent_def)
    # 1 < 0.5 * 2 == 1.0 → False → no LOW_COVERAGE_CLEAN
    assert warning != "LOW_COVERAGE_CLEAN"
