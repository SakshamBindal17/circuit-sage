"""
Structural integration tests — verify invariants of the full pipeline
without making real LLM calls. All LLM endpoints are mocked.

These tests check PROPERTIES (schema shape, no data loss, no crashes) not
specific values, so they remain valid as the board fixtures change.
"""
import sys
import os
import json
import pytest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.parser import ParserAgent
from kicad_agent.agents.strategic_engineer import ValidatorContextBuilder, StrategicEngineer
from kicad_agent.core.memory import MemoryLayer


BOARDS_DIR = os.path.join(os.path.dirname(__file__), "..", "boards")


def _board_path(name: str) -> str:
    return os.path.join(BOARDS_DIR, name)


def _parse(board_name: str) -> dict:
    path = _board_path(board_name)
    parser = ParserAgent(path)
    parser.parse()
    return parser.parsed_data


def _write_parsed(tmp_path, parsed_data: dict) -> str:
    p = tmp_path / "parsed_board.json"
    p.write_text(json.dumps(parsed_data), encoding="utf-8")
    return str(tmp_path)


# ── Parser structural tests ───────────────────────────────────────────────────

class TestParserStructural:

    def test_simple_passives_has_metadata(self):
        data = _parse("simple_passives.kicad_pcb")
        assert "parser_metadata" in data
        meta = data["parser_metadata"]
        assert "confidence" in meta
        assert "failed_checks" in meta
        assert isinstance(meta["failed_checks"], list)

    def test_single_ic_has_components(self):
        data = _parse("single_ic_board.kicad_pcb")
        assert len(data.get("components", [])) >= 1

    def test_all_components_have_required_fields(self):
        for board in ("simple_passives.kicad_pcb", "single_ic_board.kicad_pcb"):
            data = _parse(board)
            for comp in data.get("components", []):
                assert "reference" in comp, f"Component missing 'reference' in {board}"
                assert "value" in comp, f"Component missing 'value' in {board}"
                assert "component_type" in comp, f"Component missing 'component_type' in {board}"

    def test_known_bad_board_low_confidence(self):
        """known_bad_board has ICs with no power nets → low confidence expected."""
        data = _parse("known_bad_board.kicad_pcb")
        meta = data.get("parser_metadata", {})
        # Board is designed to trigger at least one failed check
        assert len(meta.get("failed_checks", [])) >= 1

    def test_parser_metadata_no_negative_counts(self):
        for board in ("simple_passives.kicad_pcb", "single_ic_board.kicad_pcb", "known_bad_board.kicad_pcb"):
            data = _parse(board)
            meta = data.get("parser_metadata", {})
            assert meta.get("raw_footprint_count", 0) >= 0
            assert meta.get("parsed_component_count", 0) >= 0


# ── ValidatorContextBuilder structural tests ──────────────────────────────────

class TestValidatorContextBuilderStructural:

    def test_context_all_refs_matches_components(self, tmp_path):
        parsed = _parse("simple_passives.kicad_pcb")
        _write_parsed(tmp_path, parsed)
        builder = ValidatorContextBuilder(str(tmp_path))
        ctx = builder.build({}, {"iteration": 0, "all_agent_results": {}, "failed_agents": {},
                                  "uncoverable_components": [], "validator_feedback_history": []})
        board_refs = {c["reference"] for c in parsed.get("components", [])}
        assert ctx.all_refs == board_refs

    def test_covered_refs_subset_of_all_refs(self, tmp_path):
        parsed = _parse("simple_passives.kicad_pcb")
        _write_parsed(tmp_path, parsed)
        builder = ValidatorContextBuilder(str(tmp_path))
        memory = {
            "iteration": 1,
            "all_agent_results": {
                "test_agent": {
                    "status": "no_issue",
                    "issues": [],
                    "recommendations": [],
                    "components_analyzed": list({c["reference"] for c in parsed.get("components", [])})[:1],
                }
            },
            "failed_agents": {},
            "uncoverable_components": [],
            "validator_feedback_history": [],
        }
        ctx = builder.build({}, memory)
        assert ctx.covered_refs.issubset(ctx.all_refs), \
            f"covered_refs {ctx.covered_refs} not subset of all_refs {ctx.all_refs}"

    def test_power_net_names_from_metadata(self, tmp_path):
        parsed = _parse("single_ic_board.kicad_pcb")
        _write_parsed(tmp_path, parsed)
        builder = ValidatorContextBuilder(str(tmp_path))
        ctx = builder.build({}, {"iteration": 0, "all_agent_results": {}, "failed_agents": {},
                                  "uncoverable_components": [], "validator_feedback_history": []})
        # single_ic_board has VCC and GND
        meta_power = parsed.get("parser_metadata", {}).get("power_net_names", [])
        for net in meta_power:
            assert net in ctx.power_net_names

    def test_normalized_net_map_populated(self, tmp_path):
        parsed = _parse("simple_passives.kicad_pcb")
        _write_parsed(tmp_path, parsed)
        builder = ValidatorContextBuilder(str(tmp_path))
        ctx = builder.build({}, {"iteration": 0, "all_agent_results": {}, "failed_agents": {},
                                  "uncoverable_components": [], "validator_feedback_history": []})
        assert len(ctx.normalized_net_map) > 0


# ── MemoryLayer structural tests ──────────────────────────────────────────────

class TestMemoryLayerStructural:

    def test_record_and_build_context_no_crash(self):
        ml = MemoryLayer()
        ml.record("agent_x", {
            "status": "no_issue",
            "severity": "none",
            "issues": [],
            "recommendations": [],
            "components_analyzed": ["R1", "C1"],
        }, iteration=1)
        ctx = ml.build_agent_context("agent_x")
        assert isinstance(ctx, str)

    def test_issue_lifecycle_key_is_agent_ref(self):
        """Persistence key must be agent::ref."""
        ml = MemoryLayer()
        ml.record("power_agent", {
            "status": "issue_found",
            "severity": "medium",
            "issues": [{"targets": [{"ref": "U1"}]}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "U1", "verdict": "finding"}],
        }, iteration=1)
        # Key must be "power_agent::U1"
        assert "power_agent::U1" in ml.issue_lifecycle
        assert "U1" not in ml.issue_lifecycle

    def test_to_dict_round_trip_preserves_lifecycle(self):
        ml = MemoryLayer()
        ml.record("agent_a", {
            "status": "issue_found",
            "severity": "high",
            "issues": [{"targets": [{"ref": "Q1"}]}],
            "recommendations": [],
            "per_ref_verdicts": [{"ref": "Q1", "verdict": "finding"}],
        }, iteration=1)
        d = ml.to_dict()
        ml2 = MemoryLayer.from_dict(d)
        assert "agent_a::Q1" in ml2.issue_lifecycle


# ── StrategicEngineer structural tests ───────────────────────────────────────

class TestStrategicEngineerStructural:

    def test_strip_verbose_fields_removes_cot(self, tmp_path):
        manifest = {"dynamic_agents_to_spawn": []}
        (tmp_path / "agent_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        se = StrategicEngineer(str(tmp_path), model_name="openai/test-model")
        results = {
            "agent_a": {
                "status": "no_issue",
                "issues": [],
                "recommendations": [],
                "per_ref_verdicts": [{"ref": "R1", "verdict": "finding"}],
                "chain_of_thought_reasoning": "VERY LONG COT THAT SHOULD BE STRIPPED",
            }
        }
        stripped = se._strip_verbose_fields(results)
        assert "chain_of_thought_reasoning" not in stripped["agent_a"]
        assert "per_ref_verdicts" in stripped["agent_a"]

    def test_find_conflict_candidates_returns_list(self, tmp_path):
        manifest = {"dynamic_agents_to_spawn": []}
        (tmp_path / "agent_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        se = StrategicEngineer(str(tmp_path), model_name="openai/test-model")
        result = se._find_conflict_candidates({})
        assert isinstance(result, list)

    def test_is_stuck_requires_two_history_entries(self, tmp_path):
        manifest = {"dynamic_agents_to_spawn": []}
        (tmp_path / "agent_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        se = StrategicEngineer(str(tmp_path), model_name="openai/test-model")
        memory = {
            "must_cover_history": [
                {"must_cover": ["U1"], "agents_attempted": {"U1": ["power_agent"]}}
            ]
        }
        assert se._is_stuck("power_agent", "U1", memory) is False
