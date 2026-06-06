"""Regression tests for deterministic workflow safety controls."""
import json

from kicad_agent.agents.dynamic_engine import DynamicAgentEngine
from kicad_agent.agents.strategic_engineer import StrategicEngineer
from kicad_agent.agents.validators.certification import normalize_conflicts
from kicad_agent.agents.validators.pipeline import ValidatorPipeline
from kicad_agent.reporting.generator import ReportGeneratorAgent


def _pipeline(tmp_path) -> ValidatorPipeline:
    return ValidatorPipeline(
        run_dir=str(tmp_path),
        model_name="openai/test-model",
        context_builder=None,
    )


def test_empty_nested_conflict_report_normalizes_to_empty_list():
    assert normalize_conflicts(
        {"conflict_detected": False, "conflicts": [], "overall_reasoning": ""}
    ) == []


def test_empty_nested_conflict_report_does_not_block_approval(tmp_path):
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": [],
        "conflicts": {"conflict_detected": False, "conflicts": []},
        "finding_ledger": {"accepted": [], "rejected": []},
    }
    final = _pipeline(tmp_path)._apply_hard_rules(result, uncoverable=[])
    assert final["status"] == "approved"
    assert final["conflicts"] == []
    assert final["approval_blockers"] == []


def test_real_conflict_blocks_approval(tmp_path):
    conflict = {
        "conflict_detected": True,
        "conflicts": [{"description": "Agents disagree"}],
    }
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": [],
        "conflicts": conflict,
        "finding_ledger": {"accepted": [], "rejected": []},
    }
    final = _pipeline(tmp_path)._apply_hard_rules(result, uncoverable=[])
    assert final["status"] == "needs_revision"
    assert final["conflicts"] == [{"description": "Agents disagree"}]
    assert "conflicts" in final["approval_blockers"]


def test_any_must_cover_ref_blocks_approval_without_prefix_stripping(tmp_path):
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": ["J1"],
        "conflicts": [],
        "finding_ledger": {"accepted": [], "rejected": []},
    }
    final = _pipeline(tmp_path)._apply_hard_rules(result, uncoverable=[])
    assert final["status"] == "needs_revision"
    assert final["must_cover"] == ["J1"]
    assert "must_cover" in final["approval_blockers"]


def test_failed_agent_blocks_approval(tmp_path):
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": [],
        "conflicts": [],
        "finding_ledger": {"accepted": [], "rejected": []},
    }
    final = _pipeline(tmp_path)._apply_hard_rules(
        result,
        uncoverable=[],
        failed_agents={"power_agent": {"error": "timeout"}},
    )
    assert final["status"] == "needs_revision"
    assert "failed_agents" in final["approval_blockers"]


def test_finding_ledger_rejects_reports_from_hallucinating_agents(tmp_path):
    memory = {
        "all_agent_results": {
            "safe_agent": {
                "report_status": "active",
                "severity": "medium",
                "issues": [{"component_or_net": "U1", "issue": "Review supply", "impact": "Reset"}],
                "recommendations": [
                    {"target_component_or_net": "U1", "recommendation": "Verify supply margin"}
                ],
            },
            "unsafe_agent": {
                "report_status": "active",
                "severity": "high",
                "issues": [{"component_or_net": "U404", "issue": "Invented issue", "impact": "Unknown"}],
                "recommendations": [],
            },
        }
    }
    ledger = _pipeline(tmp_path)._build_finding_ledger(
        memory,
        hallucinations=[{"agent_name": "unsafe_agent", "claimed_ref": "U404"}],
        conflicts=[],
    )
    assert [finding["source_agent"] for finding in ledger["accepted"]] == ["safe_agent"]
    assert [finding["source_agent"] for finding in ledger["rejected"]] == ["unsafe_agent"]


def test_focused_agents_are_persisted_and_old_reports_are_superseded():
    memory = {
        "all_agent_results": {
            "focused_u1_agent": {
                "agent_name": "focused_u1_agent",
                "status": "issue_found",
                "report_status": "active",
            }
        }
    }
    focused_def = {
        "agent_name": "focused_u1_agent",
        "role": "PCB Component Specialist",
        "required_context_chunks": ["component_U1"],
    }
    DynamicAgentEngine._register_agent_defs(memory, [focused_def])
    DynamicAgentEngine._supersede_active_reports(memory, ["focused_u1_agent"], iteration=3)

    assert memory["agent_registry"]["focused_u1_agent"] == focused_def
    assert "focused_u1_agent" not in memory["all_agent_results"]
    archived = memory["superseded_agent_results"]["focused_u1_agent"]
    assert archived[-1]["report_status"] == "superseded"
    assert archived[-1]["superseded_iteration"] == 3


def test_strategic_aggregator_never_reactivates_stale_disk_report(tmp_path):
    reports_dir = tmp_path / "agent_reports"
    reports_dir.mkdir()
    (reports_dir / "focused_u1_agent.json").write_text(
        json.dumps({"agent_name": "focused_u1_agent", "issues": [{"issue": "stale"}]}),
        encoding="utf-8",
    )
    engineer = StrategicEngineer(str(tmp_path), "openai/test-model")
    reports = engineer._gather_reports(memory={"all_agent_results": {}})
    assert reports == "{}"
    assert "stale" not in reports


def test_report_renderer_uses_only_accepted_ledger(tmp_path):
    (tmp_path / "parsed_board.json").write_text(
        json.dumps({"parser_metadata": {}, "nets": [], "tracks": [], "layers": []}),
        encoding="utf-8",
    )
    (tmp_path / "deterministic_findings.json").write_text(
        json.dumps(
            {
                "single_pin_nets": [{"issue": "RAW PRESCAN MUST NOT PUBLISH"}],
                "decoupling_issues": [],
                "unconnected_pins": [],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "safety_certification.json").write_text(
        json.dumps(
            {
                "finding_ledger": {
                    "accepted": [
                        {
                            "finding_id": "accepted-1",
                            "source_agent": "safe_agent",
                            "component_or_net": "U1",
                            "description": "Accepted description",
                            "impact": "Accepted impact",
                            "severity": "medium",
                            "recommendations": ["Accepted action"],
                        }
                    ],
                    "rejected": [
                        {
                            "finding_id": "rejected-1",
                            "source_agent": "unsafe_agent",
                            "component_or_net": "U404",
                            "description": "REJECTED DESCRIPTION MUST NOT PUBLISH",
                            "recommendations": ["REJECTED ACTION MUST NOT PUBLISH"],
                            "rejection_reasons": ["source agent has validator-rejected claims"],
                        }
                    ],
                },
                "approval_blockers": ["hallucinations"],
                "hallucinations": [{"agent_name": "unsafe_agent"}],
                "missing_checks": [],
                "must_cover": [],
                "conflicts": [],
            }
        ),
        encoding="utf-8",
    )

    report_path = ReportGeneratorAgent(str(tmp_path), "unused", "board").run(
        qa_status="needs_revision",
        iterations_done=2,
        max_iterations=5,
    )
    report = (tmp_path / "pcb_analysis_report.md").read_text(encoding="utf-8")
    assert report_path == str(tmp_path / "pcb_analysis_report.md")
    assert "Accepted description" in report
    assert "Accepted action" in report
    assert "REJECTED DESCRIPTION MUST NOT PUBLISH" not in report
    assert "REJECTED ACTION MUST NOT PUBLISH" not in report
    assert "RAW PRESCAN MUST NOT PUBLISH" not in report
    assert "rejected-1" in report


def test_low_severity_findings_do_not_block_approval(tmp_path):
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": [],
        "conflicts": [],
        "finding_ledger": {
            "accepted": [
                {
                    "finding_id": "accepted-low",
                    "source_agent": "safe_agent",
                    "component_or_net": "U1",
                    "description": "Low severity recommendation",
                    "severity": "low",
                }
            ],
            "rejected": [],
        },
    }
    final = _pipeline(tmp_path)._apply_hard_rules(result, uncoverable=[])
    assert final["status"] == "approved"
    assert final["approval_blockers"] == []


def test_medium_severity_findings_do_not_block_approval_but_are_noted(tmp_path):
    """Medium/high accepted findings are informational — they appear in the report
    for engineer review but do NOT block analysis completion."""
    result = {
        "hallucinations": [],
        "missing_checks": [],
        "must_cover": [],
        "conflicts": [],
        "finding_ledger": {
            "accepted": [
                {
                    "finding_id": "accepted-medium",
                    "source_agent": "safe_agent",
                    "component_or_net": "U1",
                    "description": "Medium severity concern",
                    "severity": "medium",
                }
            ],
            "rejected": [],
        },
    }
    final = _pipeline(tmp_path)._apply_hard_rules(result, uncoverable=[])
    assert final["status"] == "approved"
    assert final["approval_blockers"] == []
    # Findings are preserved for the report, just not as blockers
    assert len(final["accepted_findings_for_review"]) == 1
    assert final["accepted_findings_for_review"][0]["finding_id"] == "accepted-medium"

