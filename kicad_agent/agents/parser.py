"""
ParserAgent — Deterministic KiCad S-expression (.kicad_pcb) parser.
Decodes files using sexpdata and runs 5 sanity checks for data validation.
"""
import re
import json
import logging
import sexpdata
from typing import List, Dict, Any
from kicad_agent.utils.text import normalize_net_name

logger = logging.getLogger("ParserAgent")


class ParserAgent:
    def __init__(self, filepath: str):
        self.filepath = filepath
        self.parsed_data = {
            "file_type": "kicad_pcb",
            "components": [],
            "nets": []
        }

    def _get_symbol_value(self, item: Any) -> Any:
        """Extracts value from a sexpdata Symbol if necessary."""
        if isinstance(item, sexpdata.Symbol):
            return item.value()
        return item

    @staticmethod
    def _infer_component_type(ref: str, value: str, footprint: str = "") -> str:
        """Infer component type from value, ref, and footprint — does not rely on reference prefix alone."""
        v = (value or "").lower().replace("_", " ")
        r = (ref or "").upper()
        f = (footprint or "").lower()

        # Check for mechanical/graphic/decorative symbols (logos, fiducials, NPTH, mounting pads)
        mech_patterns = ["fiducial", "logo", "silk", "curved", "antistatic", "hole", "npth", "mounting"]
        if any(x in r.lower() or x in v or x in f for x in mech_patterns):
            return "mechanical"

        if "ohm" in v or v.strip() in ("0", "dnp", "nc", "na"):
            return "resistor_jumper"
        if any(x in v for x in ["uf", "nf", "pf", " f"]):
            return "capacitor"
        if any(x in v for x in ["uh", "nh", "mh", " h", "2u2", "choke", "ferrite"]):
            return "inductor"
        if "crystal" in v or "mhz" in v or "khz" in v or r.startswith("Y"):
            return "crystal_oscillator"
        if r.startswith("U"):
            return "ic"
        if r.startswith("R"):
            return "resistor"
        if r.startswith("C"):
            return "capacitor"
        if r.startswith("L"):
            return "inductor"
        if r.startswith("D"):
            return "diode_led"
        if r.startswith("P") or r.startswith("J"):
            return "connector_testpoint"
        return "unknown"

    def _parse_net(self, item: List) -> None:
        """Parses a net definition (net [code] [name])."""
        if len(item) >= 3:
            net_code = self._get_symbol_value(item[1])
            net_name = self._get_symbol_value(item[2])
            self.parsed_data["nets"].append({
                "code": net_code,
                "name": net_name
            })

    def _parse_module(self, item: List) -> None:
        """Parses a module/footprint definition."""
        footprint_name = self._get_symbol_value(item[1]) if len(item) > 1 else "Unknown"
        ref = "Unknown"
        val = "Unknown"
        location = {"x": None, "y": None, "rot": 0}
        pads_by_number: dict = {}

        for sub_item in item[2:]:
            if isinstance(sub_item, list) and len(sub_item) > 0:
                head = self._get_symbol_value(sub_item[0])
                if head == "fp_text":
                    if len(sub_item) >= 3:
                        text_type = self._get_symbol_value(sub_item[1])
                        text_val  = self._get_symbol_value(sub_item[2])
                        if text_type == "reference" and ref == "Unknown":
                            ref = str(text_val)
                        elif text_type == "value" and val == "Unknown":
                            val = str(text_val)
                elif head == "at":
                    if len(sub_item) >= 3:
                        location["x"] = self._get_symbol_value(sub_item[1])
                        location["y"] = self._get_symbol_value(sub_item[2])
                    if len(sub_item) >= 4:
                        location["rot"] = self._get_symbol_value(sub_item[3])
                elif head == "pad":
                    pad_num = str(self._get_symbol_value(sub_item[1])) if len(sub_item) > 1 else None
                    if pad_num is None:
                        continue
                    pad_info = {"number": pad_num, "net_code": None, "net_name": None}
                    for pad_sub in sub_item:
                        if isinstance(pad_sub, list) and len(pad_sub) > 0:
                            if self._get_symbol_value(pad_sub[0]) == "net" and len(pad_sub) >= 3:
                                pad_info["net_code"] = self._get_symbol_value(pad_sub[1])
                                pad_info["net_name"] = self._get_symbol_value(pad_sub[2])
                    
                    # Deduplicate by pad number
                    if pad_num not in pads_by_number:
                        pads_by_number[pad_num] = pad_info
                    elif pad_info["net_code"] is not None and pads_by_number[pad_num]["net_code"] is None:
                        pads_by_number[pad_num] = pad_info

        # Board-only footprints with no designator: generate location-based ref
        if ref == "Unknown" or ref == footprint_name:
            x = location.get("x", 0) or 0
            y = location.get("y", 0) or 0
            ref = f"{footprint_name}_at_{x}_{y}"

        self.parsed_data["components"].append({
            "reference": ref,
            "value": val,
            "footprint": footprint_name,
            "component_type": self._infer_component_type(ref, val, footprint_name),
            "location": location,
            "pads": list(pads_by_number.values()),
        })



    def _count_raw_footprints(self, filepath: str) -> int:
        """Raw scan with indent guard to prevent double-counting footprints."""
        count = 0
        with open(filepath, 'r', encoding='utf-8') as f:
            for line in f:
                stripped = line.lstrip()
                indent   = len(line) - len(stripped)
                if (stripped.startswith('(footprint ') or stripped.startswith('(module ')) and indent <= 4:
                    count += 1
        return count

    def _build_parser_metadata(self) -> dict:
        """Executes all 5 sanity verification checks to score board parser quality."""
        components = self.parsed_data["components"]
        n          = len(components)
        failed_checks: List[str] = []

        # Check 1 — Component count cross-check
        raw_footprint_count = self._count_raw_footprints(self.filepath)
        count_match = True
        if raw_footprint_count > 0:
            diff_ratio = abs(raw_footprint_count - n) / max(raw_footprint_count, 1)
            if diff_ratio > 0.05:
                failed_checks.append("count_mismatch")
                count_match = False
        elif n > 0:
            failed_checks.append("count_mismatch")
            count_match = False

        # Check 2 — Single-pin net detection
        net_connectivity: dict = {}
        for c in components:
            ref = c.get("reference", "")
            for p in c.get("pads", []):
                net_name = p.get("net_name", "")
                if net_name:
                    net_connectivity.setdefault(net_name, []).append(ref)

        single_pin_nets = [
            net for net, comps in net_connectivity.items()
            if len(set(comps)) < 2
        ]
        total_named_nets = len(net_connectivity)
        single_pin_ratio = len(single_pin_nets) / max(total_named_nets, 1)
        if single_pin_ratio > 0.30:
            failed_checks.append("excess_single_pin_nets")

        # Check 3 — Dangling components
        dangling_count = sum(
            1 for c in components
            if all(p.get("net_name", "") == "" for p in c.get("pads", []))
        )
        if n > 0 and dangling_count / n > 0.10:
            failed_checks.append("excess_dangling_components")

        # Check 4 — Power net plausibility
        _power_kw = {"vcc", "vdd", "3v3", "5v", "3.3v", "gnd", "ground", "vbat", "vmain"}
        power_net_names: List[str] = []
        for net in self.parsed_data["nets"]:
            name       = net.get("name", "")
            normalized = normalize_net_name(name)
            if any(kw in normalized for kw in _power_kw):
                power_net_names.append(name)

        _active_types = {
            "ic", "microcontroller", "regulator", "rf_ic",
            "sensor", "power_ic", "driver", "oscillator", "crystal_oscillator",
        }
        has_active   = any(c.get("component_type", "unknown") in _active_types for c in components)
        power_net_found = len(power_net_names) > 0

        if has_active and not power_net_found:
            failed_checks.append("no_power_nets_on_active_board")

        # Check 5 — Type inference rate
        if n > 0:
            type_inference_rate     = len([c for c in components
                                           if c.get("component_type", "unknown") != "unknown"]) / n
            unknown_type_components = [c.get("reference", "")
                                       for c in components
                                       if c.get("component_type", "unknown") == "unknown"]
        else:
            type_inference_rate     = 1.0
            unknown_type_components = []

        if type_inference_rate < 0.70:
            failed_checks.append("low_type_inference")

        # Set final parser confidence level
        if len(failed_checks) == 0:
            confidence = "high"
        elif failed_checks == ["low_type_inference"]:
            confidence = "medium"
        else:
            confidence = "low"

        return {
            "confidence":              confidence,
            "raw_footprint_count":     raw_footprint_count,
            "parsed_component_count":  n,
            "count_match":             count_match,
            "single_pin_nets":         single_pin_nets,
            "power_net_found":         power_net_found,
            "power_net_names":         power_net_names,
            "type_inference_rate":     round(type_inference_rate, 3),
            "unknown_type_components": unknown_type_components,
            "failed_checks":           failed_checks,
        }

    def parse(self) -> Dict[str, Any]:
        """Main parsing implementation."""
        logger.info(f"Starting S-expression parse: {self.filepath}")
        try:
            with open(self.filepath, 'r', encoding='utf-8') as f:
                content = f.read()

            parsed_sexp = sexpdata.loads(content)

            if not isinstance(parsed_sexp, list) or self._get_symbol_value(parsed_sexp[0]) != 'kicad_pcb':
                raise ValueError("Invalid KiCad PCB file format (must start with 'kicad_pcb').")

            for item in parsed_sexp[1:]:
                if isinstance(item, list) and len(item) > 0:
                    head = self._get_symbol_value(item[0])

                    if head == 'net':
                        self._parse_net(item)
                    elif head == 'module' or head == 'footprint':
                        self._parse_module(item)

            self.parsed_data["parser_metadata"] = self._build_parser_metadata()
            
            meta = self.parsed_data["parser_metadata"]
            logger.info(
                f"Successfully parsed {len(self.parsed_data['components'])} components, "
                f"{len(self.parsed_data['nets'])} nets. Confidence: {meta['confidence'].upper()}"
            )

        except Exception as e:
            logger.error(f"Failed to parse PCB: {e}")
            raise

        return self.parsed_data
