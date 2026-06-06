"""
Unit tests for HallucinationChecker closest-match naming suggestions and self-corrective naming loops.
"""
import sys
import os
import pytest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.validators.hallucination import HallucinationChecker
from kicad_agent.agents.strategic_engineer import ValidatorContext

def _make_ctx(all_refs, all_nets, cited_refs) -> ValidatorContext:
    """Build a minimal ValidatorContext for hallucination checker tests."""
    from kicad_agent.utils.text import normalize_net_name
    normalized_net_map = {normalize_net_name(n): n for n in all_nets}
    return ValidatorContext(
        all_refs              = set(all_refs),
        all_net_names         = set(all_nets),
        normalized_net_map    = normalized_net_map,
        net_connectivity      = {},
        component_nets        = {},
        component_catalog     = {},
        power_net_names       = [],
        agent_coverage        = {},
        covered_refs          = set(),
        uncoverable_refs      = set(),
        low_coverage_agents   = [],
        cited_refs            = cited_refs,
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

def test_closest_match_component_suggestion():
    """Verify that a misspelled component reference suggests the closest existing component reference."""
    ctx = _make_ctx(
        all_refs = ["U6", "Q2", "Q3", "R35", "R36", "C12"],
        all_nets = [],
        cited_refs = [("power_agent", {"kind": "component", "ref": "U6-NC-Pad17"})]
    )
    
    checker = HallucinationChecker(llm=MagicMock())
    result = checker.run(ctx)
    
    assert len(result.existence_hallucinations) == 1
    halluc = result.existence_hallucinations[0]
    assert halluc.agent_name == "power_agent"
    assert halluc.target.ref == "U6-NC-Pad17"
    assert "Did you mean component: 'U6'" in halluc.verdict

def test_closest_match_net_suggestion():
    """Verify that a simplified or misspelled net name suggests the exact canonical net name."""
    ctx = _make_ctx(
        all_refs = [],
        all_nets = ["/GPIO13\\I2C-SDA", "/GPIO5\\SPI_CS", "GND", "+3.3V"],
        cited_refs = [("connectivity_agent", {"kind": "net", "ref": "I2C-SDA"})]
    )
    
    checker = HallucinationChecker(llm=MagicMock())
    result = checker.run(ctx)
    
    assert len(result.existence_hallucinations) == 1
    halluc = result.existence_hallucinations[0]
    assert halluc.agent_name == "connectivity_agent"
    assert halluc.target.ref == "I2C-SDA"
    assert "Did you mean net: '/GPIO13\\\\I2C-SDA'" in halluc.verdict or "Did you mean net: '/GPIO13\\I2C-SDA'" in halluc.verdict

def test_valid_references_pass_cleanly():
    """Verify that correct component and net references pass validation without generating hallucinations."""
    ctx = _make_ctx(
        all_refs = ["U6", "Q2", "R35"],
        all_nets = ["/GPIO13\\I2C-SDA", "GND"],
        cited_refs = [("power_agent", {"kind": "component", "ref": "U6"}), ("connectivity_agent", {"kind": "net", "ref": "/GPIO13\\I2C-SDA"})]
    )
    
    checker = HallucinationChecker(llm=MagicMock())
    result = checker.run(ctx)
    
    assert len(result.existence_hallucinations) == 0
