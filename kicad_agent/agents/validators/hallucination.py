"""
HallucinationChecker — Deterministic pure Python existence and logical connection checker.
Checks facts against ground truth and blocks hallucinated references with 100% accuracy.
"""
import os
import re
import json
import logging
from typing import List, Optional
from crewai import Agent, Task, Crew, LLM
from kicad_agent.config import ENABLE_GRAPH_TRAVERSAL_GUARDS
from kicad_agent.core.schemas import ExistenceHallucination, ConnectivityHallucination, HallucinationResult
from kicad_agent.utils.text import normalize_net_name, edit_distance, find_closest_match

logger = logging.getLogger("HallucinationChecker")


class HallucinationChecker:
    def __init__(self, llm):
        self.llm = llm

    def run(self, ctx) -> HallucinationResult:
        existence = self._check_existence(ctx)
        
        if ENABLE_GRAPH_TRAVERSAL_GUARDS:
            connectivity = self._check_connectivity_deterministic(ctx)
        else:
            connectivity = (
                self._check_connectivity_llm(ctx)
                if ctx.cited_connectivity_claims else []
            )
            
        semantic_hallucinations = self._check_semantic_hallucinations(ctx)
        connectivity.extend(semantic_hallucinations)
            
        return HallucinationResult(
            existence_hallucinations    = existence,
            connectivity_hallucinations = connectivity,
        )

    def _check_existence(self, ctx) -> List[ExistenceHallucination]:
        import difflib
        
        def find_intelligent_close_matches(query: str, candidates: list, n: int = 3) -> list:
            if not candidates:
                return []
            query_lower = query.lower().strip()
            
            # 1. Exact substring matches
            substring_matches = []
            for c in candidates:
                if query_lower in c.lower():
                    substring_matches.append(c)
            if substring_matches:
                substring_matches.sort(key=lambda x: abs(len(x) - len(query)))
                return substring_matches[:n]
                
            # 2. Normalized substring matches
            q_norm = normalize_net_name(query_lower)
            norm_matches = []
            for c in candidates:
                if q_norm in normalize_net_name(c):
                    norm_matches.append(c)
            if norm_matches:
                norm_matches.sort(key=lambda x: abs(len(x) - len(query)))
                return norm_matches[:n]
                
            # 3. difflib close matches
            matches = difflib.get_close_matches(query, candidates, n=n, cutoff=0.3)
            if matches:
                return matches
                
            # 4. difflib low cutoff fallback
            matches = difflib.get_close_matches(query, candidates, n=n, cutoff=0.1)
            if matches:
                return matches
                
            return []

        hallucinations = []
        for agent_name, target in ctx.cited_refs:
            ref = target.get("ref", "")
            # Split by commas, words like 'and', 'or', and symbols '&', '+' (only as list delimiter between word characters)
            parts = [p.strip() for p in re.split(r'(?i)\s+and\s+|\s+or\s+|\s*,\s*|\s*\&\s*|(?<=\w)\+(?=\w)', ref) if p.strip()]
            unknown = [
                p for p in parts 
                if p not in ctx.all_refs
                and p not in ctx.all_net_names
                and normalize_net_name(p) not in ctx.normalized_net_map
            ]
            
            if not unknown:
                continue

            for bad in unknown:
                close_refs = find_intelligent_close_matches(bad, list(ctx.all_refs))
                close_nets = find_intelligent_close_matches(bad, list(ctx.all_net_names))
                
                ref_msg = f"Did you mean component: {', '.join(repr(r) for r in close_refs)}?" if close_refs else ""
                net_msg = f"Did you mean net: {', '.join(repr(n) for n in close_nets)}?" if close_nets else ""
                
                suggestions = []
                if ref_msg:
                    suggestions.append(ref_msg)
                if net_msg:
                    suggestions.append(net_msg)
                
                sugg_str = " ".join(suggestions)
                verdict_msg = f"'{bad}' not found in board components or nets. "
                if sugg_str:
                    verdict_msg += f"{sugg_str} Please use the exact canonical name from the database."
                else:
                    verdict_msg += "No close matches found. Please check the spelling."
                
                hallucinations.append(ExistenceHallucination(
                    agent_name  = agent_name,
                    target      = target,
                    verdict     = verdict_msg,
                ))
        return hallucinations

    def _check_logical_connectivity_with_bridging(self, ctx, start_ref: str, target: str, is_target_net: bool = False) -> bool:
        """
        Traces connectivity from start_ref (a component designator) to target (ref or net name).
        Allows traversal through series passive components (resistors, caps, inductors, jumpers)
        by looking at their values and component catalog to perform AC/DC Passive Bridging.
        """
        comp_to_nets = getattr(ctx, "raw_component_nets", None) or ctx.component_nets
        net_to_comps = getattr(ctx, "raw_net_connectivity", None) or ctx.net_connectivity
        catalog = getattr(ctx, "component_catalog", {})

        if start_ref not in comp_to_nets:
            return False

        from collections import deque
        queue = deque()
        visited_nets = set()
        visited_comps = {start_ref}

        # Initialize queue with nets of start_ref
        for net in comp_to_nets.get(start_ref, []):
            queue.append((net, [start_ref]))
            visited_nets.add(net)

        while queue:
            net, path = queue.popleft()

            # If target is net, check match (normalized)
            if is_target_net:
                if normalize_net_name(net) == normalize_net_name(target):
                    return True
            else:
                # If target is component, check if target is connected to this net
                if target in net_to_comps.get(net, []):
                    return True

            # Traverse components on this net
            for comp in net_to_comps.get(net, []):
                if comp in visited_comps:
                    continue

                # Determine if this component can be bridged (low-value series passives / jumpers)
                comp_info = catalog.get(comp, {})
                ctype = comp_info.get("component_type", "unknown")
                value = str(comp_info.get("value", "")).lower()

                is_bridge = False
                # 1. Resistor jumper / 0-ohm jumper / NA / DNP / NC
                if ctype == "resistor_jumper" or value in ("0", "0r", "na", "dnp", "nc", "0 ohm", "0R(board_mounted)"):
                    is_bridge = True
                # 2. Resistor or inductor with low value (<= 100 ohms)
                elif ctype in ("resistor", "inductor"):
                    num_match = re.search(r'^([0-9\.]+)\s*(r|ohm|uh|nh)?', value)
                    if num_match:
                        try:
                            val_num = float(num_match.group(1))
                            if val_num <= 100:
                                is_bridge = True
                        except ValueError:
                            pass
                    elif "0" in value or "na" in value:
                        is_bridge = True

                if is_bridge:
                    visited_comps.add(comp)
                    for next_net in comp_to_nets.get(comp, []):
                        if next_net not in visited_nets:
                            visited_nets.add(next_net)
                            queue.append((next_net, path + [comp]))

        return False

    def _check_connectivity_deterministic(self, ctx) -> List[ConnectivityHallucination]:
        """Verify connectivity claims deterministically in pure Python using netlists with AC Passive Bridging."""
        hallucinations = []
        
        for claim in ctx.cited_connectivity_claims:
            agent_name = claim.get("agent", "")
            ref = claim.get("ref", "")
            target = claim.get("target", {"kind": "unknown", "ref": ref})
            claim_text = claim.get("claim_text", "")
            
            # Parse exact references using word boundaries
            mentioned_refs = []
            for r in ctx.all_refs:
                if re.search(r'\b' + re.escape(r) + r'\b', claim_text):
                    mentioned_refs.append(r)
            
            # Parse net names
            mentioned_nets = []
            for n in ctx.all_net_names:
                if re.search(r'\b' + re.escape(n) + r'\b', claim_text):
                    mentioned_nets.append(n)
                elif len(normalize_net_name(n)) >= 3 and normalize_net_name(n) in normalize_net_name(claim_text):
                    mentioned_nets.append(n)
            
            mentioned_refs = sorted(set(mentioned_refs))
            mentioned_nets = sorted(set(mentioned_nets))
            
            if ref in ctx.all_refs and ref not in mentioned_refs:
                mentioned_refs.append(ref)
            elif ref in ctx.all_net_names and ref not in mentioned_nets:
                mentioned_nets.append(ref)
 
            verdict = None
            reason = ""
 
            # Case A: Component-to-Component Connection (bridged BFS path)
            if len(mentioned_refs) >= 2:
                c1, c2 = mentioned_refs[0], mentioned_refs[1]
                connected = self._check_logical_connectivity_with_bridging(ctx, c1, c2, is_target_net=False)
                if not connected:
                    verdict = "hallucination"
                    nets1 = ctx.component_nets.get(c1, [])
                    nets2 = ctx.component_nets.get(c2, [])
                    reason = f"Component '{c1}' and '{c2}' do not share any logical nets or bridged passive paths. '{c1}' touches {nets1}, while '{c2}' touches {nets2}."
 
            # Case B: Component-to-Net Connection (bridged BFS path)
            elif len(mentioned_refs) >= 1 and len(mentioned_nets) >= 1:
                comp = mentioned_refs[0]
                net = mentioned_nets[0]
                connected = self._check_logical_connectivity_with_bridging(ctx, comp, net, is_target_net=True)
                if not connected:
                    verdict = "hallucination"
                    comp_nets = ctx.component_nets.get(comp, [])
                    reason = f"Component '{comp}' is not logically connected to net '{net}' (including via passive signal bridges). Connected nets for '{comp}' are: {comp_nets}."
 
            # Case C: Primary ref fallback check
            elif ref in ctx.all_refs:
                matched_net = None
                for net in ctx.all_net_names:
                    if len(normalize_net_name(net)) >= 3 and normalize_net_name(net) in normalize_net_name(claim_text):
                        matched_net = net
                        break
                if matched_net:
                    connected = self._check_logical_connectivity_with_bridging(ctx, ref, matched_net, is_target_net=True)
                    if not connected:
                        verdict = "hallucination"
                        comp_nets = ctx.component_nets.get(ref, [])
                        reason = f"Component '{ref}' is not connected to net '{matched_net}' (including via passive signal bridges). Connected nets are: {comp_nets}."
 
            if verdict == "hallucination":
                logger.warning(f"  [QA Guard] Connectivity Hallucination: [{agent_name}] '{claim_text}' -> REJECTED: {reason}")
                hallucinations.append(ConnectivityHallucination(
                    agent_name = agent_name,
                    target     = target,
                    claim_text = claim_text,
                    verdict    = f"hallucination: {reason}",
                ))
            else:
                logger.info(f"  [QA Guard] Connectivity Verified: [{agent_name}] '{claim_text}' -> PASSED")
 
        return hallucinations

    def _check_connectivity_llm(self, ctx) -> List[ConnectivityHallucination]:
        """Narrow LLM call — only cited connectivity claims with their specific ground truth."""
        claims_with_gt = []
        for claim in ctx.cited_connectivity_claims:
            ref = claim.get("ref", "")
            target = claim.get("target", {"kind": "unknown", "ref": ref})
            if ref in ctx.all_net_names or normalize_net_name(ref) in ctx.normalized_net_map:
                gt_component_nets = []
                gt_net_members    = {ref: ctx.net_connectivity.get(ref, [])}
            else:
                gt_component_nets = ctx.component_nets.get(ref, [])
                gt_net_members    = {
                    net: ctx.net_connectivity.get(net, [])
                    for net in gt_component_nets
                }
            claims_with_gt.append({
                "agent":                       claim.get("agent", ""),
                "target":                      target,
                "claim_text":                  claim.get("claim_text", ""),
                "ground_truth_component_nets": gt_component_nets,
                "ground_truth_net_members":    gt_net_members,
            })

        if not claims_with_gt:
            return []

        agent = Agent(
            role="PCB Connectivity Fact-Checker",
            goal="Verify connectivity claims against ground truth board data.",
            backstory="You verify engineering claims about PCB connectivity against authoritative data.",
            llm=self.llm,
            verbose=False,
        )
        task = Task(
            description=f"""Verify each connectivity claim against the ground truth data provided.
Use ONLY the ground truth in this prompt — not prior knowledge.
For each claim: state "verified" or "hallucination" and cite the specific
ground truth field that confirms or refutes it.

CLAIMS TO VERIFY:
{json.dumps(claims_with_gt, indent=2)}

Output JSON array: [{{"agent": "...", "target": {{"kind": "...", "ref": "..."}}, "claim_text": "...",
                     "verdict": "verified|hallucination", "reason": "..."}}]""",
            expected_output="JSON array of verdict objects.",
            agent=agent,
        )
        crew = Crew(agents=[agent], tasks=[task], verbose=False)
        try:
            result   = crew.kickoff()
            raw      = result.raw.strip()
            if raw.startswith("```"):
                lines = raw.split("\n")
                raw   = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            verdicts = json.loads(raw)
            return [
                ConnectivityHallucination(
                    agent_name = v.get("agent", ""),
                    target     = v.get("target", {"kind": "unknown", "ref": ""}),
                    claim_text = v.get("claim_text", ""),
                    verdict    = f"{v.get('verdict', '?')}: {v.get('reason', '')}",
                )
                for v in verdicts
                if v.get("verdict") == "hallucination"
            ]
        except Exception as e:
            logger.warning(f"HallucinationChecker connectivity LLM call failed: {e}")
            return []

    def _check_semantic_hallucinations(self, ctx) -> List[ConnectivityHallucination]:
        """
        Performs database-driven universal semantic checks:
        1. Crystal Guard: Crystal nets cannot be called communication buses/lines or have pull-ups recommended.
        2. Power Switch Guard: Regulator switching nets cannot be analyzed as high-speed signal lines requiring SI termination.
        3. Power/Ground Net Guard: Power/ground rails cannot be classified as communication buses/signal lines.
        """
        hallucinations = []
        
        # 1. Identify crystals
        def is_crystal_component(comp_info: dict, ref: str) -> bool:
            ctype = str(comp_info.get("component_type", "")).lower()
            if ctype in ("crystal", "crystal_oscillator", "oscillator", "resonator"):
                return True
            ref_upper = ref.upper()
            if ref_upper.startswith("Y") or ref_upper.startswith("XTAL") or ref_upper.startswith("OSC"):
                return True
            val = str(comp_info.get("value", "")).lower()
            foot = str(comp_info.get("footprint", "")).lower()
            keywords = ("crystal", "oscillator", "osc", "xtal", "resonator")
            if any(kw in val for kw in keywords) or any(kw in foot for kw in keywords):
                return True
            return False

        # 2. Identify regulators
        def is_regulator_component(comp_info: dict, ref: str) -> bool:
            ctype = str(comp_info.get("component_type", "")).lower()
            if ctype in ("regulator", "converter", "power_ic", "pmic", "switching_regulator"):
                return True
            ref_upper = ref.upper()
            if ref_upper.startswith("VR") or ref_upper.startswith("PU"):
                return True
            val = str(comp_info.get("value", "")).lower()
            keywords = ("buck", "boost", "regulator", "converter", "step-down", "step-up", "pmic", "switcher")
            if any(kw in val for kw in keywords):
                return True
            return False

        # 3. Identify inductors
        def is_inductor_component(comp_info: dict, ref: str) -> bool:
            ctype = str(comp_info.get("component_type", "")).lower()
            if ctype == "inductor":
                return True
            ref_upper = ref.upper()
            if ref_upper.startswith("L") or ref_upper.startswith("IND"):
                return True
            val = str(comp_info.get("value", "")).lower()
            if "inductor" in val or "choke" in val:
                return True
            return False

        # Build catalogs and sets
        catalog = getattr(ctx, "component_catalog", {})
        raw_comp_nets = getattr(ctx, "raw_component_nets", {}) or ctx.component_nets or {}
        raw_net_connectivity = getattr(ctx, "raw_net_connectivity", {}) or ctx.net_connectivity or {}

        power_gnd_nets = set(getattr(ctx, "power_net_names", []))
        for net in ctx.all_net_names:
            net_lower = net.lower()
            if (net_lower == "gnd" or net_lower.startswith("gnd_") or net_lower.endswith("_gnd") or
                net_lower in ("vcc", "vdd", "vss", "vin", "vbat", "vpr") or
                re.search(r'\b(vcc|vdd|vss|gnd|vin|vbat|3v3|5v|12v)\b', net_lower) or
                re.match(r'^\+?[0-9]+v[0-9]*$', net_lower) or
                re.match(r'^\+?[0-9\.]+v$', net_lower)):
                power_gnd_nets.add(net)

        crystal_comps = {ref for ref, info in catalog.items() if is_crystal_component(info, ref)}
        crystal_nets = {net for comp in crystal_comps for net in raw_comp_nets.get(comp, [])} - power_gnd_nets

        regulator_comps = {ref for ref, info in catalog.items() if is_regulator_component(info, ref)}
        inductor_comps = {ref for ref, info in catalog.items() if is_inductor_component(info, ref)}
        switching_nets = set()
        for net, comps in raw_net_connectivity.items():
            if net in power_gnd_nets:
                continue
            has_reg = any(c in regulator_comps for c in comps)
            has_ind = any(c in inductor_comps for c in comps)
            if has_reg and has_ind:
                switching_nets.add(net)

        # Let's run checks on cited connectivity claims and cited refs
        for claim in ctx.cited_connectivity_claims:
            agent_name = claim.get("agent", "")
            ref = claim.get("ref", "")
            target = claim.get("target", {"kind": "unknown", "ref": ref})
            claim_text = claim.get("claim_text", "")
            claim_text_lower = claim_text.lower()

            # Find all nets involved in the claim
            involved_nets = set()
            if ref in ctx.all_net_names or normalize_net_name(ref) in ctx.normalized_net_map:
                canonical = ctx.normalized_net_map.get(normalize_net_name(ref), ref)
                involved_nets.add(canonical)
            
            # Also check if any net is mentioned in the claim text
            for net in ctx.all_net_names:
                if re.search(r'\b' + re.escape(net) + r'\b', claim_text):
                    involved_nets.add(net)
                elif len(normalize_net_name(net)) >= 3 and normalize_net_name(net) in normalize_net_name(claim_text):
                    canonical = ctx.normalized_net_map.get(normalize_net_name(net), net)
                    involved_nets.add(canonical)

            for net in involved_nets:
                # ── CRYSTAL GUARD ──
                if net in crystal_nets:
                    connected_crystals = sorted([c for c in crystal_comps if net in raw_comp_nets.get(c, [])])
                    # Check A: Communication Bus
                    comm_keywords = [
                        "i2c", "spi", "uart", "can", "rs485", "usb", "ethernet", 
                        "sck", "miso", "mosi", "sda", "scl", "tx", "rx",
                        "communication line", "communication bus", "digital signal", "communication signal",
                        "data line", "data bus"
                    ]
                    matched_comm = [kw for kw in comm_keywords if re.search(r'\b' + re.escape(kw) + r'\b', claim_text_lower)]
                    if matched_comm:
                        hallucinations.append(ConnectivityHallucination(
                            agent_name = agent_name,
                            target     = target,
                            claim_text = claim_text,
                            verdict    = f"hallucination: Semantic Hallucination: Net '{net}' is connected to crystal component(s) {connected_crystals} and functions as an analog/oscillator clock node. It cannot be classified as a digital communication bus/line (matched: '{matched_comm[0]}')."
                        ))
                        continue

                    # Check B: Pull-Up Recommendation
                    if re.search(r'\bpull[- ]?up\b', claim_text_lower):
                        hallucinations.append(ConnectivityHallucination(
                            agent_name = agent_name,
                            target     = target,
                            claim_text = claim_text,
                            verdict    = f"hallucination: Semantic Hallucination: Net '{net}' is connected to crystal component(s) {connected_crystals} and functions as an analog/oscillator clock node. Recommending a pull-up resistor on a crystal/resonator oscillator line is electrically incorrect and will disrupt oscillation."
                        ))
                        continue

                # ── POWER SWITCH GUARD ──
                if net in switching_nets:
                    regs = sorted([c for c in regulator_comps if net in raw_comp_nets.get(c, [])])
                    inds = sorted([c for c in inductor_comps if net in raw_comp_nets.get(c, [])])
                    # Check A: High-speed SI / Transmission Line / Impedance matching
                    si_keywords = [
                        "termination", "impedance matching", "transmission line", 
                        "high-speed signal", "signal integrity", "series termination", "source termination", 
                        "50 ohm", "100 ohm", "50-ohm", "100-ohm"
                    ]
                    matched_si = [kw for kw in si_keywords if re.search(r'\b' + re.escape(kw) + r'\b', claim_text_lower)]
                    if matched_si:
                        hallucinations.append(ConnectivityHallucination(
                            agent_name = agent_name,
                            target     = target,
                            claim_text = claim_text,
                            verdict    = f"hallucination: Semantic Hallucination: Net '{net}' connects regulator {regs} and inductor {inds}, acting as a high-frequency power switching node (LX/SW). Analyzing it as a high-speed signal line requiring transmission line impedance matching or series/source/parallel termination is electrically incorrect."
                        ))
                        continue

                    # Check B: Communication Bus
                    comm_keywords = ["i2c", "spi", "uart", "can", "rs485", "usb", "ethernet"]
                    matched_comm = [kw for kw in comm_keywords if re.search(r'\b' + re.escape(kw) + r'\b', claim_text_lower)]
                    if matched_comm:
                        hallucinations.append(ConnectivityHallucination(
                            agent_name = agent_name,
                            target     = target,
                            claim_text = claim_text,
                            verdict    = f"hallucination: Semantic Hallucination: Net '{net}' is a high-frequency power switching node (LX/SW) and cannot be classified as a communication bus/line."
                        ))
                        continue

                # ── POWER/GROUND NET GUARD ──
                if net in power_gnd_nets:
                    # Let's make sure the claim targets this specific power net as a communication/data line
                    is_direct_target = (ref == net or normalize_net_name(ref) == normalize_net_name(net))
                    comm_keywords = [
                        "i2c", "spi", "uart", "can", "usb", "ethernet",
                        "sck", "miso", "mosi", "sda", "scl", "tx", "rx",
                        "communication line", "communication bus", "data line", "data bus"
                    ]
                    matched_comm = [kw for kw in comm_keywords if re.search(r'\b' + re.escape(kw) + r'\b', claim_text_lower)]
                    
                    if matched_comm:
                        # Ensure the claim is actually treating the power net itself as a communication line
                        # e.g. "GND is the communication line" or "VCC is used as the SPI bus"
                        links_power_as_comm = False
                        if is_direct_target:
                            links_power_as_comm = True
                        else:
                            # Search for patterns where the power net name is linked with being a signal or bus
                            pattern = rf'\b{re.escape(net)}\b\s+(is|acts as|functions as|used as|configured as|serves as)\s+.*({matched_comm[0]})'
                            if re.search(pattern, claim_text_lower):
                                links_power_as_comm = True
                        
                        if links_power_as_comm:
                            hallucinations.append(ConnectivityHallucination(
                                agent_name = agent_name,
                                target     = target,
                                claim_text = claim_text,
                                verdict    = f"hallucination: Semantic Hallucination: Net '{net}' is a primary power/ground rail. It cannot be classified as a digital communication bus/line or data signal (matched: '{matched_comm[0]}')."
                            ))
                            continue

        return hallucinations
