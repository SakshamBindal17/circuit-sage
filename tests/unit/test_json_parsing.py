"""
Unit tests for DynamicAgentEngine JSON parsing and extraction functions:
- _extract_first_json_object()
- _parse_raw_output()
"""
import sys
import os
import pytest

# Ensure parent directory is on path to import dynamic_agent_engine
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kicad_agent.utils.text import extract_first_json_object as _extract_first_json_object, parse_raw_output as _parse_raw_output


# ==============================================================================
# Tests for _extract_first_json_object()
# ==============================================================================

def test_extract_simple_json():
    """Extracts a simple single-level JSON object."""
    raw = '{"key": "value"}'
    assert _extract_first_json_object(raw) == '{"key": "value"}'


def test_extract_json_with_conversational_padding():
    """Extracts JSON object when padded with text before and after."""
    raw = 'Here is the requested output: {"status": "no_issue", "issues": []} Hope this helps!'
    assert _extract_first_json_object(raw) == '{"status": "no_issue", "issues": []}'


def test_extract_nested_braces():
    """Correctly handles nested curly braces inside JSON object structure."""
    raw = 'Some text before {"outer": {"inner": "value", "list": [1, 2]}} and text after.'
    assert _extract_first_json_object(raw) == '{"outer": {"inner": "value", "list": [1, 2]}}'


def test_extract_nested_braces_in_string_literal():
    """Correctly handles literal curly braces inside string values without cutting off."""
    raw = 'JSON block: {"description": "A field containing } closing brace and { opening brace", "code": 200} block end'
    expected = '{"description": "A field containing } closing brace and { opening brace", "code": 200}'
    assert _extract_first_json_object(raw) == expected


def test_extract_malformed_no_closing_brace():
    """If no matching closing brace is found, returns from the first opening brace to the end."""
    raw = 'Text before {"status": "truncated", "severity": "none'
    assert _extract_first_json_object(raw) == '{"status": "truncated", "severity": "none'


def test_extract_no_opening_brace():
    """If no opening brace is present, returns the original raw string."""
    raw = 'No braces here'
    assert _extract_first_json_object(raw) == 'No braces here'


# ==============================================================================
# Tests for _parse_raw_output()
# ==============================================================================

def test_parse_clean_json():
    """Parses a perfectly clean JSON string."""
    raw = '{"agent_name": "test_agent", "status": "no_issue", "severity": "none"}'
    parsed = _parse_raw_output(raw)
    assert isinstance(parsed, dict)
    assert parsed["agent_name"] == "test_agent"
    assert parsed["status"] == "no_issue"
    assert parsed["severity"] == "none"


def test_parse_markdown_json_fence():
    """Parses JSON wrapped inside markdown code fences with 'json' tag."""
    raw = """
```json
{
  "agent_name": "power_agent",
  "status": "issue_found",
  "severity": "high"
}
```
"""
    parsed = _parse_raw_output(raw)
    assert isinstance(parsed, dict)
    assert parsed["agent_name"] == "power_agent"
    assert parsed["status"] == "issue_found"
    assert parsed["severity"] == "high"


def test_parse_markdown_plain_fence():
    """Parses JSON wrapped inside plain markdown code fences without tag."""
    raw = """
```
{
  "agent_name": "rf_agent",
  "status": "no_issue",
  "severity": "none"
}
```
"""
    parsed = _parse_raw_output(raw)
    assert isinstance(parsed, dict)
    assert parsed["agent_name"] == "rf_agent"
    assert parsed["status"] == "no_issue"


def test_parse_ast_literal_eval_fallback():
    """Parses Python dict syntax (single quotes) using ast.literal_eval fallback."""
    raw = "{'agent_name': 'python_dict', 'status': 'no_issue', 'issues': []}"
    parsed = _parse_raw_output(raw)
    assert isinstance(parsed, dict)
    assert parsed["agent_name"] == "python_dict"
    assert parsed["status"] == "no_issue"
    assert parsed["issues"] == []


def test_parse_padded_markdown_json():
    """Parses padded conversational responses containing markdown JSON fences."""
    raw = """Certainly! I analyzed the PCB, and here is my structured response:

```json
{
  "agent_name": "thermal_agent",
  "status": "issue_found",
  "severity": "medium",
  "issues": [
    {"issue": "U2 heats up", "component_or_net": "U2", "impact": "thermal throttling"}
  ]
}
```

Let me know if you want me to look at any other components!"""
    parsed = _parse_raw_output(raw)
    assert isinstance(parsed, dict)
    assert parsed["agent_name"] == "thermal_agent"
    assert parsed["status"] == "issue_found"
    assert parsed["issues"][0]["component_or_net"] == "U2"


def test_parse_truncated_invalid_raises_value_error():
    """Truncated or invalid string formats raise ValueError with raw snippet."""
    raw = '{"agent_name": "broken_agent", "status": "issue_found", "severity":'
    with pytest.raises(ValueError) as excinfo:
        _parse_raw_output(raw)
    assert "Cannot parse LLM output as JSON or Python dict" in str(excinfo.value)
    assert "broken_agent" in str(excinfo.value)
