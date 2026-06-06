"""
Deterministic Rule-Based Pre-Scan Layer for KiCad PCBs.
Identifies open circuits, unconnected MCU pins, missing decoupling capacitors,
and mechanical components to bypass, injecting them directly into the validation context.
"""
import re
import logging
from typing import Dict, List, Any
from kicad_agent.utils.text import normalize_net_name

logger = logging.getLogger("DeterministicPreScan")

class DeterministicPreScan:
    def __init__(self, parsed_data: dict):
        self.parsed_data = parsed_data
        self.components = parsed_data.get("components", [])
        self.nets = parsed_data.get("nets", [])
        self.tracks = parsed_data.get("tracks", [])
        
        # Build maps for fast lookups
        self.comp_map = {c["reference"]: c for c in self.components}
        self.net_connectivity = {}
        self.comp_nets = {}
        self.net_to_pads = {}  # net_name -> list of (comp_ref, pad_num)
        
        for c in self.components:
            ref = c["reference"]
            self.comp_nets[ref] = set()
            for p in c.get("pads", []):
                net_name = p.get("net_name")
                if net_name:
                    self.comp_nets[ref].add(net_name)
                    self.net_connectivity.setdefault(net_name, set()).add(ref)
                    self.net_to_pads.setdefault(net_name, []).append((ref, p["number"]))

    def run_checks(self) -> dict:
        """Runs all deterministic electrical checks and returns candidate issues."""
        single_pin = self._check_single_pin_nets()
        decoupling = self._check_decoupling_caps()
        unconnected_pins = self._check_unconnected_active_pins()
        
        return {
            "single_pin_nets": single_pin,
            "decoupling_issues": decoupling,
            "unconnected_pins": unconnected_pins
        }

    def _check_single_pin_nets(self) -> List[dict]:
        """Finds nets that are connected to exactly 1 pad (open circuits)."""
        candidates = []
        for net, pads in self.net_to_pads.items():
            if not net:
                continue
            # Skip standard unconnected flags
            if "unconnected" in net.lower() or "nc" in net.lower():
                continue
            if len(pads) == 1:
                comp, pad = pads[0]
                candidates.append({
                    "rule_id": "PRESCAN_001",
                    "confidence": "low",
                    "limitations": "Cannot verify if this pin is intentionally unused or grounded internally.",
                    "evidence_ids": [],
                    "net": net,
                    "component": comp,
                    "pad": pad,
                    "description": f"Candidate single-pin net: Net '{net}' is routed to pad {pad} on {comp} but connects nowhere else."
                })
        return candidates

    def _check_decoupling_caps(self) -> List[dict]:
        """Verifies if active ICs connected to power nets have decoupling caps."""
        candidates = []
        
        # 1. Identify primary power and ground nets
        power_nets = set()
        gnd_nets = set()
        for net in self.net_to_pads.keys():
            net_lower = net.lower()
            if "gnd" in net_lower or net_lower == "ground":
                gnd_nets.add(net)
            elif re.search(r'\b(vcc|vdd|vss|vin|vbat|3v3|5v|12v)\b', net_lower) or re.match(r'^\+?[0-9\.]+v$', net_lower) or re.match(r'^\+?[0-9]+v[0-9]*$', net_lower):
                power_nets.add(net)

        if not power_nets or not gnd_nets:
            return []

        # 2. Find all capacitors that connect a power net to GND (decoupling capacitors)
        decoupling_caps = set()
        for ref, c in self.comp_map.items():
            if c.get("component_type") == "capacitor" or ref.startswith("C"):
                nets = self.comp_nets.get(ref, set())
                has_power = any(n in power_nets for n in nets)
                has_gnd = any(n in gnd_nets for n in nets)
                if has_power and has_gnd:
                    decoupling_caps.add(ref)

        # 3. Audit active ICs
        for ref, c in self.comp_map.items():
            ctype = c.get("component_type", "unknown")
            if ctype in ("ic", "microcontroller", "regulator") or (ref.startswith("U") and ctype != "mechanical"):
                nets = self.comp_nets.get(ref, set())
                ic_power_nets = nets & power_nets
                if not ic_power_nets:
                    continue
                
                # Check if this IC shares any power net with at least one decoupling capacitor
                for pnet in ic_power_nets:
                    # Find decoupling capacitors connected to this specific power net
                    sharing_caps = [cap for cap in decoupling_caps if pnet in self.comp_nets[cap]]
                    if not sharing_caps:
                        candidates.append({
                            "rule_id": "PRESCAN_002",
                            "confidence": "medium",
                            "limitations": "Assumes standard decoupling rules; cannot verify internal IC capacitance or layout proximity.",
                            "evidence_ids": [],
                            "component": ref,
                            "net": pnet,
                            "description": f"Candidate missing decoupling: Active IC '{ref}' connects to power rail '{pnet}' but lacks explicit decoupling capacitors on this rail."
                        })
        return candidates

    def _check_unconnected_active_pins(self) -> List[dict]:
        """Finds active IC pins that are floating (not connected to any net)."""
        candidates = []
        for ref, c in self.comp_map.items():
            # Only check active ICs (like U1, U2, etc.)
            if ref.startswith("U") and c.get("component_type", "unknown") not in ("mechanical", "unknown"):
                unconnected_pads = []
                for p in c.get("pads", []):
                    net = p.get("net_name", "")
                    if not net or "unconnected" in net.lower():
                        unconnected_pads.append(p["number"])
                if unconnected_pads:
                    candidates.append({
                        "rule_id": "PRESCAN_003",
                        "confidence": "low",
                        "limitations": "Cannot verify if these pins are intentionally left floating per datasheet.",
                        "evidence_ids": [],
                        "component": ref,
                        "pads": unconnected_pads,
                        "description": f"Candidate floating pins: Component {ref} has unconnected pins: {', '.join(unconnected_pads)}."
                    })
        return candidates
