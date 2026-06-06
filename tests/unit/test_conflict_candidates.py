"""
Unit tests for StrategicEngineer._find_conflict_candidates() — symmetric bug fix.
"""
import sys
import os
import json
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.strategic_engineer import StrategicEngineer


def _make_se(tmp_path) -> StrategicEngineer:
    manifest = {"dynamic_agents_to_spawn": []}
    (tmp_path / "agent_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return StrategicEngineer(str(tmp_path), model_name="openai/test-model")


def _stripped(agent_name: str, recs: list) -> dict:
    """Build a minimal stripped_results dict for one agent."""
    return {
        agent_name: {
            "status": "issue_found",
            "issues": [],
            "recommendations": recs,
            "components_analyzed": [],
        }
    }


def test_symmetric_contradiction_detected_a_add_b_remove(tmp_path):
    """Agent A says 'add capacitor', Agent B says 'remove capacitor' — must detect."""
    se = _make_se(tmp_path)
    stripped = {
        "power_agent": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C1"}], "recommendation": "add a decoupling capacitor here"}
            ],
        },
        "signal_agent": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C1"}], "recommendation": "remove the capacitor, it causes ringing"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    assert len(candidates) >= 1
    targets = [c["target"].get("ref", "") for c in candidates]
    assert "C1" in targets


def test_symmetric_contradiction_detected_b_add_a_remove(tmp_path):
    """Reversed order — Agent A says 'remove', Agent B says 'add' — symmetric check must still fire."""
    se = _make_se(tmp_path)
    stripped = {
        "agent_a": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "R5"}], "recommendation": "eliminate the pull-down resistor"}
            ],
        },
        "agent_b": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "R5"}], "recommendation": "install a pull-down resistor for stability"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    targets = [c["target"].get("ref", "") for c in candidates]
    assert "R5" in targets, "Symmetric case (B add, A remove) must be detected"


def test_same_direction_is_flagged_for_llm_review(tmp_path):
    """Both agents say 'add' — they target the same component, so it must be flagged for LLM review."""
    se = _make_se(tmp_path)
    stripped = {
        "agent_a": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C2"}], "recommendation": "add a 100nF bypass cap"}
            ],
        },
        "agent_b": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C2"}], "recommendation": "add a 10uF bulk capacitor"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    c2_conflicts = [c for c in candidates if c["target"].get("ref", "") == "C2"]
    assert len(c2_conflicts) == 1, "Collision on C2 must be flagged as a candidate for the LLM to verify"


def test_no_candidates_when_different_targets(tmp_path):
    """Contradictory verbs but on DIFFERENT components — no conflict."""
    se = _make_se(tmp_path)
    stripped = {
        "agent_a": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C3"}], "recommendation": "add a bypass cap"}
            ],
        },
        "agent_b": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "R7"}], "recommendation": "remove the pull-down"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    assert len(candidates) == 0


def test_increase_decrease_contradiction(tmp_path):
    """'increase value' vs 'decrease value' on same component → detected."""
    se = _make_se(tmp_path)
    stripped = {
        "thermal_agent": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "R3"}], "recommendation": "increase resistance to limit current"}
            ],
        },
        "power_agent": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "R3"}], "recommendation": "reduce the resistance for better power delivery"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    targets = [c["target"].get("ref", "") for c in candidates]
    assert "R3" in targets


def test_enable_disable_contradiction(tmp_path):
    """'enable pull-up' vs 'disable internal pull-up' → detected."""
    se = _make_se(tmp_path)
    stripped = {
        "agent_a": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "U2"}], "recommendation": "connect the internal pull-up on GPIO pin"}
            ],
        },
        "agent_b": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "U2"}], "recommendation": "disconnect the pull-up to avoid bus contention"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    targets = [c["target"].get("ref", "") for c in candidates]
    assert "U2" in targets


def test_no_candidates_single_agent(tmp_path):
    """Single agent with contradictory-sounding recs on same component — only multi-agent matters."""
    se = _make_se(tmp_path)
    stripped = {
        "confused_agent": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "C1"}], "recommendation": "add bypass cap"},
                {"targets": [{"kind": "component", "ref": "C1"}], "recommendation": "remove bypass cap"},
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    assert len(candidates) == 0, "Single-agent recommendations must not generate conflict candidates"


def test_empty_results_no_crash(tmp_path):
    """Empty stripped_results → empty candidates list, no exception."""
    se = _make_se(tmp_path)
    candidates = se._find_conflict_candidates({})
    assert candidates == []


def test_pull_up_pull_down_contradiction(tmp_path):
    """'pull up' vs 'pull down' on same net → detected."""
    se = _make_se(tmp_path)
    stripped = {
        "agent_a": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "/SDA"}], "recommendation": "add a pull-up resistor to 3.3V"}
            ],
        },
        "agent_b": {
            "recommendations": [
                {"targets": [{"kind": "component", "ref": "/SDA"}], "recommendation": "add a pull down resistor to GND"}
            ],
        },
    }
    candidates = se._find_conflict_candidates(stripped)
    targets = [c["target"].get("ref", "") for c in candidates]
    assert "/SDA" in targets
