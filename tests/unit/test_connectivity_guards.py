"""
Unit tests for HallucinationChecker._check_connectivity_deterministic().
Verifies logical net connection validations and regex-based reference extraction.
"""
import sys
import os
import pytest
from unittest.mock import MagicMock

# Ensure parent directory is on path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kicad_agent.agents.validators.hallucination import HallucinationChecker
from kicad_agent.core.schemas import ConnectivityHallucination


class DummyContext:
    """Mock context containing board netlist and connectivity information."""
    def __init__(self):
        self.all_refs = ["U1", "R1", "R2", "C1", "U10"]
        self.all_net_names = ["GND", "VCC", "SIG_A", "SIG_B"]
        self.normalized_net_map = {
            "gnd": "GND",
            "vcc": "VCC",
            "siga": "SIG_A",
            "sigb": "SIG_B"
        }
        # Component to nets mapping
        self.component_nets = {
            "U1": ["GND", "VCC", "SIG_A"],
            "R1": ["VCC", "SIG_A"],
            "R2": ["GND", "SIG_B"],
            "C1": ["GND", "VCC"],
            "U10": ["SIG_B"]
        }
        # Net to components mapping
        self.net_connectivity = {
            "GND": ["U1", "R2", "C1"],
            "VCC": ["U1", "R1", "C1"],
            "SIG_A": ["U1", "R1"],
            "SIG_B": ["R2", "U10"]
        }
        self.cited_connectivity_claims = []


def test_guard_passes_when_components_share_nets():
    """If U1 and R1 share nets (VCC, SIG_A), check passes with no hallucinations."""
    ctx = DummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "power_agent",
            "target": {"kind": "component", "ref": "R1"},
            "ref": "R1",
            "claim_text": "U1 is connected to R1 on the SIG_A net."
        }
    ]
    
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_connectivity_deterministic(ctx)
    assert len(hallucs) == 0


def test_guard_rejects_disconnected_components():
    """If U1 and U10 share no nets, check flags a connectivity hallucination."""
    ctx = DummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "rf_agent",
            "target": {"kind": "component", "ref": "U10"},
            "ref": "U10",
            "claim_text": "U1 is physically connected to U10 on the board."
        }
    ]
    
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_connectivity_deterministic(ctx)
    assert len(hallucs) == 1
    h = hallucucs = hallucs[0]
    assert h.agent_name == "rf_agent"
    assert h.target.ref == "U10"
    assert "do not share any logical nets" in h.verdict
    assert "U1" in h.verdict
    assert "U10" in h.verdict


def test_guard_passes_when_component_touches_net():
    """If U1 is connected to net GND, check passes with no hallucinations."""
    ctx = DummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "connectivity_agent",
            "target": {"kind": "component", "ref": "U1"},
            "ref": "U1",
            "claim_text": "U1 Pin 1 connects to GND."
        }
    ]
    
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_connectivity_deterministic(ctx)
    assert len(hallucs) == 0


def test_guard_rejects_disconnected_net():
    """If U10 does not touch VCC, check flags a connectivity hallucination."""
    ctx = DummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "power_agent",
            "target": {"kind": "component", "ref": "U10"},
            "ref": "U10",
            "claim_text": "U10 pin is connected to net VCC."
        }
    ]
    
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_connectivity_deterministic(ctx)
    assert len(hallucs) == 1
    h = hallucs[0]
    assert h.agent_name == "power_agent"
    assert h.target.ref == "U10"
    assert "is not logically connected to net" in h.verdict
    assert "VCC" in h.verdict


def test_word_boundary_ref_extraction():
    """Matches exact ref 'U1' but does NOT match substring of 'U10' incorrectly."""
    ctx = DummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "connectivity_agent",
            "target": {"kind": "component", "ref": "U10"},
            "ref": "U10",
            "claim_text": "U10 connects to R2."  # contains 'U10' and 'R2' (connected on SIG_B)
        }
    ]
    
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_connectivity_deterministic(ctx)
    # U10 touches ['SIG_B'], R2 touches ['GND', 'SIG_B'] -> shared net is SIG_B -> should pass
    assert len(hallucs) == 0


class SemanticDummyContext:
    def __init__(self):
        self.all_refs = ["Y1", "U1", "L1", "D1", "R1", "GND", "VCC"]
        self.all_net_names = ["GND", "VCC", "XTAL_IN", "SW_NODE"]
        self.normalized_net_map = {
            "gnd": "GND",
            "vcc": "VCC",
            "xtalin": "XTAL_IN",
            "swnode": "SW_NODE"
        }
        self.component_catalog = {
            "Y1": {"component_type": "crystal", "value": "16MHz", "footprint": "XTAL-4PIN"},
            "U1": {"component_type": "regulator", "value": "AP2112", "footprint": "SOT-23-5"},
            "L1": {"component_type": "inductor", "value": "4.7uH", "footprint": "0805"},
            "R1": {"component_type": "resistor", "value": "10k", "footprint": "0402"},
        }
        self.component_nets = {
            "Y1": ["XTAL_IN", "GND"],
            "U1": ["SW_NODE", "VCC", "GND"],
            "L1": ["SW_NODE", "VCC"],
            "R1": ["VCC", "GND"],
        }
        self.net_connectivity = {
            "GND": ["Y1", "U1", "R1"],
            "VCC": ["U1", "L1", "R1"],
            "XTAL_IN": ["Y1"],
            "SW_NODE": ["U1", "L1"],
        }
        self.raw_component_nets = self.component_nets
        self.raw_net_connectivity = self.net_connectivity
        self.power_net_names = ["GND", "VCC"]
        self.cited_connectivity_claims = []
        self.cited_refs = []


def test_crystal_guard_rejects_comm_claim():
    ctx = SemanticDummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "clock_agent",
            "target": {"kind": "component", "ref": "XTAL_IN"},
            "ref": "XTAL_IN",
            "claim_text": "XTAL_IN net is a high-speed SPI/I2C communication bus."
        }
    ]
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_semantic_hallucinations(ctx)
    assert len(hallucs) == 1
    assert "functions as an analog/oscillator clock node" in hallucs[0].verdict
    assert "SPI/I2C" in hallucs[0].claim_text


def test_crystal_guard_rejects_pullup_recommendation():
    ctx = SemanticDummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "clock_agent",
            "target": {"kind": "component", "ref": "Y1"},
            "ref": "Y1",
            "claim_text": "We recommend placing a 10k pull-up resistor on XTAL_IN net."
        }
    ]
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_semantic_hallucinations(ctx)
    assert len(hallucs) == 1
    assert "pull-up resistor on a crystal/resonator oscillator line is electrically incorrect" in hallucs[0].verdict


def test_power_switch_guard_rejects_si_termination_claim():
    ctx = SemanticDummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "si_agent",
            "target": {"kind": "component", "ref": "SW_NODE"},
            "ref": "SW_NODE",
            "claim_text": "Net SW_NODE requires series termination and 50 ohm impedance matching."
        }
    ]
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_semantic_hallucinations(ctx)
    assert len(hallucs) == 1
    assert "acting as a high-frequency power switching node (LX/SW)" in hallucs[0].verdict


def test_power_gnd_net_guard_rejects_comm_claim():
    ctx = SemanticDummyContext()
    ctx.cited_connectivity_claims = [
        {
            "agent": "i2c_agent",
            "target": {"kind": "component", "ref": "GND"},
            "ref": "GND",
            "claim_text": "GND is configured as the communication line."
        }
    ]
    checker = HallucinationChecker(llm=MagicMock())
    hallucs = checker._check_semantic_hallucinations(ctx)
    assert len(hallucs) == 1
    assert "primary power/ground rail. It cannot be classified as a digital communication" in hallucs[0].verdict

