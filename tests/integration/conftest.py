"""
Shared fixtures for integration tests.
All integration tests are structural (no LLM calls) — they verify property
guarantees of the pipeline using real parsers, context builders, and validators
with mocked LLM endpoints.
"""
import sys
import os
import json
import pytest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

BOARDS_DIR = os.path.join(os.path.dirname(__file__), "..", "boards")


def _board_path(name: str) -> str:
    return os.path.join(BOARDS_DIR, name)


@pytest.fixture
def simple_passives_board():
    return _board_path("simple_passives.kicad_pcb")


@pytest.fixture
def single_ic_board():
    return _board_path("single_ic_board.kicad_pcb")


@pytest.fixture
def known_bad_board():
    return _board_path("known_bad_board.kicad_pcb")


@pytest.fixture
def mock_llm():
    """LLM mock that returns a minimal valid JSON response for any call."""
    llm = MagicMock()
    llm.call.return_value = json.dumps({
        "status": "no_issue",
        "severity": "none",
        "chain_of_thought_reasoning": "No issues detected.",
        "issues": [],
        "recommendations": [],
        "components_analyzed": [],
    })
    return llm


@pytest.fixture
def parsed_simple_passives(simple_passives_board):
    """Parse the simple_passives board and return parsed_data dict."""
    from kicad_agent.agents.parser import ParserAgent
    parser = ParserAgent(simple_passives_board)
    parser.parse()
    return parser.parsed_data


@pytest.fixture
def parsed_single_ic(single_ic_board):
    """Parse the single_ic board and return parsed_data dict."""
    from kicad_agent.agents.parser import ParserAgent
    parser = ParserAgent(single_ic_board)
    parser.parse()
    return parser.parsed_data
