import pytest
from kicad_agent.core.prescan import DeterministicPreScan

def test_deterministic_prescan_checks():
    # Mock parsed board data
    parsed_data = {
        "components": [
            {
                "reference": "U1",
                "value": "MCU",
                "component_type": "microcontroller",
                "pads": [
                    {"number": "1", "net_name": "+3.3V"},
                    {"number": "2", "net_name": "GND"},
                    {"number": "3", "net_name": "/RESET"},
                    {"number": "4", "net_name": ""}  # floating
                ]
            },
            {
                "reference": "C1",
                "value": "0.1uF",
                "component_type": "capacitor",
                "pads": [
                    {"number": "1", "net_name": "+3.3V"},
                    {"number": "2", "net_name": "GND"}
                ]
            },
            {
                "reference": "R1",
                "value": "10k",
                "component_type": "resistor",
                "pads": [
                    {"number": "1", "net_name": "/RESET"},
                    {"number": "2", "net_name": "Net-(R1-Pad2)"}  # single-pin net
                ]
            }
        ],
        "nets": [
            {"name": "+3.3V", "code": 1},
            {"name": "GND", "code": 2},
            {"name": "/RESET", "code": 3},
            {"name": "Net-(R1-Pad2)", "code": 4}
        ],
        "tracks": []
    }

    prescanner = DeterministicPreScan(parsed_data)
    findings = prescanner.run_checks()

    # 1. Single pin net check
    single_pin_nets = findings["single_pin_nets"]
    assert len(single_pin_nets) == 1
    assert single_pin_nets[0]["net"] == "Net-(R1-Pad2)"
    assert single_pin_nets[0]["component"] == "R1"

    # 2. Decoupling capacitor check
    # U1 is connected to +3.3V, C1 connects +3.3V to GND, so U1 has a decoupling capacitor on +3.3V.
    # No decoupling capacitor findings should be reported for +3.3V rail.
    assert len(findings["decoupling_issues"]) == 0

    # 3. Unconnected active pins check
    unconnected = findings["unconnected_pins"]
    assert len(unconnected) == 1
    assert unconnected[0]["component"] == "U1"
    assert "4" in unconnected[0]["pads"]
