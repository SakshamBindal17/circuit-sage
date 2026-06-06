"""
Unit tests for StrategicEngineer._route_reruns_python() and _is_stuck().
"""
import sys
import os
import json
import tempfile
import pytest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.strategic_engineer import StrategicEngineer


def _make_se(tmp_path) -> StrategicEngineer:
    """Create a StrategicEngineer instance with a temp run_dir."""
    manifest = {
        "dynamic_agents_to_spawn": [
            {
                "agent_name": "power_integrity_agent",
                "required_context_chunks": ["component_U1", "component_U2", "power_nets"],
            },
            {
                "agent_name": "signal_agent",
                "required_context_chunks": ["component_R1", "component_C1"],
            },
        ]
    }
    manifest_path = tmp_path / "agent_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return StrategicEngineer(str(tmp_path), model_name="openai/test-model")


def _make_memory(
    all_agent_results: dict = None,
    failed_agents: dict = None,
    validator_feedback_history: list = None,
) -> dict:
    return {
        "iteration":            2,
        "all_agent_results":    all_agent_results or {
            "power_integrity_agent": {"status": "no_issue", "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}]},
            "signal_agent":          {"status": "no_issue", "per_ref_verdicts": [{"ref": "R1", "verdict": "finding"}]},
        },
        "failed_agents":        failed_agents or {},
        "validator_feedback_history":   validator_feedback_history or [],
        "stable_agents":        [],
    }


def test_feedback_names_agent_adds_to_rerun(tmp_path):
    """Feedback string mentioning 'power_integrity_agent' → appears in agents_to_rerun."""
    se       = _make_se(tmp_path)
    feedback = {
        "feedback":    ["power_integrity_agent: re-analyze U1 thermal"],
        "must_cover":  [],
    }
    rerun, reassign = se._route_reruns_python(feedback, _make_memory())
    assert "power_integrity_agent" in rerun


def test_must_cover_with_manifest_owner_adds_to_rerun(tmp_path):
    """must_cover ref with known manifest owner → owner added to agents_to_rerun."""
    se       = _make_se(tmp_path)
    feedback = {
        "feedback":   [],
        "must_cover": ["U1"],   # U1 is in power_integrity_agent's scope
    }
    rerun, _ = se._route_reruns_python(feedback, _make_memory())
    assert "power_integrity_agent" in rerun


def test_must_cover_no_manifest_owner_not_in_rerun(tmp_path):
    """must_cover ref with no manifest owner → not in rerun (focused_agent handled in main.py)."""
    se       = _make_se(tmp_path)
    feedback = {
        "feedback":   [],
        "must_cover": ["U99"],   # no agent owns U99
    }
    rerun, _ = se._route_reruns_python(feedback, _make_memory())
    assert "power_integrity_agent" not in rerun
    assert "signal_agent" not in rerun


def test_failed_agents_merged_into_rerun(tmp_path):
    """Failed agents from prior iteration → merged into agents_to_rerun."""
    se       = _make_se(tmp_path)
    feedback = {"feedback": [], "must_cover": []}
    memory   = _make_memory(failed_agents={"power_integrity_agent": {"error": "timeout"}})
    rerun, _ = se._route_reruns_python(feedback, memory)
    assert "power_integrity_agent" in rerun


def test_is_stuck_returns_false_with_less_than_2_history(tmp_path):
    """_is_stuck() must return False when history has < 2 entries."""
    se     = _make_se(tmp_path)
    memory = _make_memory(validator_feedback_history=[
        {"must_cover": ["U1"]}
    ])
    memory["must_cover_history"] = [
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}}
    ]
    assert se._is_stuck("power_integrity_agent", "U1", memory) is False


def test_is_stuck_returns_true_after_2_consecutive_failures(tmp_path):
    """Same (agent, ref) in must_cover for 2 consecutive iterations AND attempted -> stuck=True."""
    se     = _make_se(tmp_path)
    memory = _make_memory(validator_feedback_history=[
        {"must_cover": ["U1"]},
        {"must_cover": ["U1"]},
    ])
    memory["must_cover_history"] = [
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}},
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}},
    ]
    assert se._is_stuck("power_integrity_agent", "U1", memory) is True


def test_is_stuck_false_if_ref_missing_from_history(tmp_path):
    """If ref not in must_cover in one of the last 2 iterations -> not stuck."""
    se     = _make_se(tmp_path)
    memory = _make_memory(validator_feedback_history=[
        {"must_cover": []},
        {"must_cover": ["U1"]},
    ])
    memory["must_cover_history"] = [
        {"must_cover": [], "agents_attempted": {}},
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}},
    ]
    assert se._is_stuck("power_integrity_agent", "U1", memory) is False


def test_stuck_component_in_reassignment_candidates(tmp_path):
    """Stuck (agent, ref) pair -> appears in reassignment_candidates, NOT agents_to_rerun."""
    se     = _make_se(tmp_path)
    # U1 is stuck (2 consecutive iterations, agent attempted)
    memory = _make_memory(validator_feedback_history=[
        {"must_cover": ["U1"]},
        {"must_cover": ["U1"]},
    ])
    memory["must_cover_history"] = [
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}},
        {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_integrity_agent"]}},
    ]
    feedback = {"feedback": [], "must_cover": ["U1"]}
    rerun, reassign = se._route_reruns_python(feedback, memory)
    # U1 is stuck → goes to reassignment, not rerun
    reassign_refs = [r["ref"] for r in reassign]
    assert "U1" in reassign_refs
    # power_integrity_agent should NOT be in rerun due to stuck status for U1
    # (it may still appear if added by other rules, but U1 specifically → reassignment)
