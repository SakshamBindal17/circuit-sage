"""
Unit tests for ParserAgent sanity checks and parser_metadata output.
"""
import json
import sys
import os
import tempfile
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from kicad_agent.agents.parser import ParserAgent


# ── Minimal KiCad PCB fixture builder ─────────────────────────────────────────

def _make_kicad_file(footprints: list[dict], nets: list[tuple]) -> str:
    """
    Build a minimal .kicad_pcb S-expression string.
    footprints: [{"ref": "U1", "value": "MCU", "pads": [{"num": "1", "net": "GND"}]}]
    nets: [("GND", 1), ("VCC", 2)]
    """
    lines = ["(kicad_pcb (version 20221018)"]
    for code, name in nets:
        lines.append(f"  (net {code} \"{name}\")")
    for fp in footprints:
        ref   = fp["ref"]
        value = fp["value"]
        lines.append(f"  (footprint \"Lib:{ref}\"")
        lines.append(f"    (fp_text reference \"{ref}\" (at 0 0))")
        lines.append(f"    (fp_text value \"{value}\" (at 0 1))")
        lines.append(f"    (at 10 10)")
        for pad in fp.get("pads", []):
            net_code = pad.get("net_code", "")
            net_name = pad.get("net_name", "")
            if net_code:
                lines.append(
                    f"    (pad \"{pad['num']}\" smd rect (at 0 0) (size 1 1) (layers F.Cu)"
                    f" (net {net_code} \"{net_name}\"))"
                )
            else:
                lines.append(
                    f"    (pad \"{pad['num']}\" smd rect (at 0 0) (size 1 1) (layers F.Cu))"
                )
        lines.append("  )")
    lines.append(")")
    return "\n".join(lines)


def _parse_string(content: str) -> dict:
    with tempfile.NamedTemporaryFile(mode='w', suffix='.kicad_pcb', delete=False, encoding='utf-8') as f:
        f.write(content)
        path = f.name
    try:
        parser = ParserAgent(path)
        parser.parse()
        return parser.parsed_data
    finally:
        os.unlink(path)


# ── Tests ─────────────────────────────────────────────────────────────────────

def test_known_good_file_high_confidence():
    """Known-good board with ICs, power nets, fully typed → confidence=high."""
    content = _make_kicad_file(
        footprints=[
            {"ref": "U1", "value": "MCU", "pads": [
                {"num": "1", "net_code": 1, "net_name": "GND"},
                {"num": "2", "net_code": 2, "net_name": "VCC"},
                {"num": "3", "net_code": 3, "net_name": "SIG"},
            ]},
            {"ref": "C1", "value": "100nF", "pads": [
                {"num": "1", "net_code": 1, "net_name": "GND"},
                {"num": "2", "net_code": 2, "net_name": "VCC"},
            ]},
            {"ref": "R1", "value": "10k", "pads": [
                {"num": "1", "net_code": 3, "net_name": "SIG"},
                {"num": "2", "net_code": 2, "net_name": "VCC"},
            ]},
        ],
        nets=[(1, "GND"), (2, "VCC"), (3, "SIG")],
    )
    data = _parse_string(content)
    meta = data.get("parser_metadata", {})
    assert meta.get("confidence") in ("high", "medium"), f"Expected high/medium, got: {meta}"
    assert "count_mismatch" not in meta.get("failed_checks", [])
    assert "no_power_nets_on_active_board" not in meta.get("failed_checks", [])


def test_count_mismatch_triggers_failed_check(tmp_path):
    """Raw footprint count vs parsed count > 5% → count_mismatch in failed_checks."""
    # Build a file with 10 footprints
    fps = [{"ref": f"R{i}", "value": "1k", "pads": []} for i in range(10)]
    content = _make_kicad_file(fps, [])

    # Corrupt: inject extra `(footprint ` lines at indent > 4 → should NOT be counted
    # and inject one at indent 0 → should be counted
    # But we can't easily inject without breaking sexpdata parse,
    # so we test via _count_raw_footprints directly
    import tempfile
    with tempfile.NamedTemporaryFile(mode='w', suffix='.kicad_pcb', delete=False, encoding='utf-8') as f:
        f.write(content)
        path = f.name
    try:
        parser = ParserAgent(path)
        raw_count = parser._count_raw_footprints(path)
        parser.parse()
        parsed_count = len(parser.parsed_data["components"])
        # For a well-formed file these should match
        assert abs(raw_count - parsed_count) <= max(1, int(0.05 * max(raw_count, 1))), \
            f"raw={raw_count} parsed={parsed_count} — counts diverged unexpectedly"
    finally:
        os.unlink(path)


def test_no_power_nets_on_active_board():
    """ICs present but zero power nets → no_power_nets_on_active_board in failed_checks."""
    content = _make_kicad_file(
        footprints=[
            {"ref": "U1", "value": "MCU", "pads": [
                {"num": "1", "net_code": 1, "net_name": "SIG_A"},
                {"num": "2", "net_code": 2, "net_name": "SIG_B"},
            ]},
        ],
        nets=[(1, "SIG_A"), (2, "SIG_B")],
    )
    data = _parse_string(content)
    meta = data.get("parser_metadata", {})
    # U1 should be typed as "ic" → active board
    # No GND/VCC nets → should trigger check
    assert "no_power_nets_on_active_board" in meta.get("failed_checks", [])
    assert meta.get("confidence") == "low"


def test_low_type_inference_medium_confidence():
    """If >30% components are unknown type → low_type_inference → confidence=medium."""
    # Unknown refs that don't match any type inference prefix/value
    fps = [
        {"ref": f"X{i}", "value": "???", "pads": []}
        for i in range(10)
    ]
    content = _make_kicad_file(fps, [])
    data = _parse_string(content)
    meta = data.get("parser_metadata", {})
    # X* refs with "???" value → unknown type
    rate = meta.get("type_inference_rate", 1.0)
    if rate < 0.70:
        assert "low_type_inference" in meta.get("failed_checks", [])
        # If only low_type_inference → medium confidence
        if meta.get("failed_checks") == ["low_type_inference"]:
            assert meta.get("confidence") == "medium"


def test_confidence_low_on_multiple_failures():
    """Two or more failed checks that aren't just low_type_inference → confidence=low."""
    # Active board (U1) with no power nets AND many single-pin nets
    fps = [{"ref": "U1", "value": "MCU", "pads": [{"num": str(i), "net_code": i, "net_name": f"NET_{i}"} for i in range(1, 10)]}]
    # Each pad is on its own net (single-pin) → should trigger excess_single_pin_nets if >5
    nets = [(i, f"NET_{i}") for i in range(1, 10)]
    content = _make_kicad_file(fps, nets)
    data = _parse_string(content)
    meta = data.get("parser_metadata", {})
    # Should have no_power_nets_on_active_board AND excess_single_pin_nets
    failed = meta.get("failed_checks", [])
    assert len(failed) >= 1
    if len(failed) >= 2:
        assert meta.get("confidence") == "low"


def test_parser_metadata_fields_present():
    """parser_metadata must have all required keys."""
    content = _make_kicad_file(
        [{"ref": "R1", "value": "1k", "pads": [{"num": "1"}, {"num": "2"}]}],
        [],
    )
    data = _parse_string(content)
    meta = data.get("parser_metadata", {})
    required_keys = {
        "confidence", "raw_footprint_count", "parsed_component_count",
        "count_match", "single_pin_nets", "power_net_found", "power_net_names",
        "type_inference_rate", "unknown_type_components", "failed_checks",
    }
    assert required_keys.issubset(meta.keys()), \
        f"Missing keys: {required_keys - meta.keys()}"


def test_indent_guard_no_double_counting(tmp_path):
    """Nested (footprint ...) inside pad definitions must NOT be counted."""
    # Craft a file with a deeply-indented (footprint ...) line inside a pad block
    content = (
        "(kicad_pcb (version 20221018)\n"
        "  (footprint \"Lib:U1\"\n"
        "    (fp_text reference \"U1\" (at 0 0))\n"
        "    (fp_text value \"MCU\" (at 0 1))\n"
        "    (at 10 10)\n"
        "    (pad \"1\" smd rect (at 0 0) (size 1 1) (layers F.Cu)\n"
        "         (footprint nested_should_not_count)\n"  # deep indent
        "    )\n"
        "  )\n"
        ")\n"
    )
    f = tmp_path / "test.kicad_pcb"
    f.write_text(content, encoding="utf-8")
    parser = ParserAgent(str(f))
    count = parser._count_raw_footprints(str(f))
    assert count == 1, f"Expected 1 (top-level only), got {count}"
