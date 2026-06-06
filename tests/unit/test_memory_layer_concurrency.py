"""
Unit tests for MemoryLayer thread safety and persistence key behavior.
"""
import sys
import os
import threading
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.core.memory import MemoryLayer


def _make_result(ref: str, issue_text: str = "test issue") -> dict:
    return {
        "status":    "issue_found",
        "severity":  "medium",
        "issues":    [{"targets": [{"ref": ref}], "issue": issue_text, "impact": "test"}],
        "recommendations": [],
        "per_ref_verdicts": [{"ref": ref, "verdict": "finding"}],
    }


def test_concurrent_record_all_writes_persisted():
    """10 threads concurrently calling record() — all 10 writes must persist."""
    ml  = MemoryLayer()
    n   = 10
    errors: list = []

    def _worker(i):
        try:
            ml.record(f"agent_{i}", _make_result(f"U{i}"), iteration=1)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Thread errors: {errors}"
    assert len(ml.agent_history) == n, \
        f"Expected {n} agent entries, got {len(ml.agent_history)}"


def test_mixed_read_write_no_corruption():
    """Mixed read/write threads must not cause KeyError or corrupt dict state."""
    ml = MemoryLayer()
    # Pre-populate one agent
    ml.record("power_agent", _make_result("U1"), iteration=1)

    errors: list = []

    def _writer(i):
        try:
            ml.record(f"agent_{i}", _make_result(f"C{i}"), iteration=2)
        except Exception as e:
            errors.append(("write", i, e))

    def _reader():
        try:
            _ = ml.build_agent_context("power_agent")
        except Exception as e:
            errors.append(("read", e))

    threads = []
    for i in range(5):
        threads.append(threading.Thread(target=_writer, args=(i,)))
        threads.append(threading.Thread(target=_reader))

    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Thread errors: {errors}"


def test_persistence_key_same_component_different_agents():
    """Same component flagged by two different agents -> separate persistence entries."""
    ml = MemoryLayer()
    ml.record("power_agent",   _make_result("U1", "power issue"),   iteration=1)
    ml.record("signal_agent",  _make_result("U1", "signal issue"),  iteration=2)

    # Key is agent_name::ref -> they should be isolated
    assert "power_agent::U1" in ml.issue_lifecycle
    assert "signal_agent::U1" in ml.issue_lifecycle
    assert "U1" not in ml.issue_lifecycle
    lc = ml.issue_lifecycle["power_agent::U1"]
    assert 1 in lc["iterations"]


def test_persistent_unresolved_flag_after_3_iterations():
    """Issue appearing in 3+ iterations -> persistent_unresolved=True."""
    ml = MemoryLayer()
    for iteration in range(1, 4):
        ml.record("power_agent", _make_result("U1"), iteration=iteration)

    lc = ml.issue_lifecycle.get("power_agent::U1", {})
    assert lc.get("persistent_unresolved") is True


def test_no_severity_escalation():
    """Auto-escalation (severity→high) is removed. Severity stays as reported."""
    ml = MemoryLayer()
    result = _make_result("U1")
    result["severity"] = "medium"
    for iteration in range(1, 5):
        ml.record("power_agent", result, iteration=iteration)

    # severity should NOT be forced to "high" in issue_lifecycle
    lc = ml.issue_lifecycle.get("power_agent::U1", {})
    # persistent_unresolved may be True, but no "severity" escalation in lifecycle
    assert "severity" not in lc or lc.get("severity") is None, \
        "issue_lifecycle should not store a severity field (auto-escalation removed)"


def test_to_dict_from_dict_roundtrip():
    """Serialization roundtrip must preserve all data."""
    ml = MemoryLayer()
    ml.record("agent_a", _make_result("U1"), iteration=1)
    ml.record("agent_b", _make_result("C3"), iteration=2)

    d   = ml.to_dict()
    ml2 = MemoryLayer.from_dict(d)

    assert ml2.agent_history.keys() == ml.agent_history.keys()
    assert ml2.issue_lifecycle.keys() == ml.issue_lifecycle.keys()
