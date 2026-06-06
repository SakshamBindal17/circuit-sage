"""
DynamicAgentEngine — Spawns and executes specialist LLM agents in parallel.
Gathers agent-targeted context data, injects memory layers, and validates output coverage.
"""
import os
import json
import hashlib
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional
from crewai import Agent, Task, Crew, LLM

from kicad_agent.config import (
    CONTEXT_CHAR_LIMIT, MAX_CONCURRENT_AGENTS, ENABLE_CONTEXT_SLICING,
    LOG_RAW_PROMPTS,
)
from kicad_agent.core.schemas import AgentReport
from kicad_agent.utils.file_io import atomic_write_json
from kicad_agent.utils.text import parse_raw_output, normalize_net_name
from kicad_agent.utils.crew_helpers import crew_kickoff_with_retry

logger = logging.getLogger("DynamicAgentEngine")


class DynamicAgentEngine:
    def __init__(
        self,
        run_dir: str,
        parsed_data: dict,
        manifest_path: str,
        model_name: str,
        debug_mode: bool = True,
        tracer = None,
    ):
        self.run_dir = run_dir
        self.parsed_data = parsed_data
        self.manifest_path = manifest_path
        self.debug_mode = debug_mode
        self.llm = LLM(model=model_name, temperature=0.1)
        self.reports_dir = os.path.join(run_dir, "agent_reports")
        os.makedirs(self.reports_dir, exist_ok=True)
        self.tracer = tracer
        self._memory_lock = threading.Lock()

    def _extract_context(self, context_requests: List[dict], agent_def: Optional[dict] = None) -> str:
        """Extracts context data for the agent. If ENABLE_CONTEXT_SLICING is true,
        it performs precision dynamic scope filtering and sub-graph isolation to prune unrelated board data."""
        extracted: dict = {}
        power_kw = {"VDD", "GND", "VCC", "BATT", "PWR", "3V3", "5V", "VBUS", "VMCU", "VIN", "VOUT", "VSYS"}

        # Build net→components and component→nets maps for graph traversal
        net_to_comps: dict = {}
        comp_to_nets: dict = {}
        for c in self.parsed_data.get("components", []):
            ref = c.get("reference", "")
            nets_for_comp = []
            for p in c.get("pads", []):
                net_name = p.get("net_name", "")
                if net_name:
                    net_to_comps.setdefault(net_name, []).append(ref)
                    nets_for_comp.append(net_name)
            if ref:
                comp_to_nets[ref] = sorted(set(nets_for_comp))

        # Precision Slicing Algorithm
        sliced_refs: Optional[set] = None
        if ENABLE_CONTEXT_SLICING and agent_def:
            agent_name = agent_def.get("agent_name", "").lower()
            role = agent_def.get("role", "").lower()

            seed_components = set()
            seed_nets = set()
            for req in context_requests:
                kind = req.get("kind")
                ref = req.get("ref", "")
                if kind == "component":
                    seed_components.add(ref)
                elif kind == "net":
                    seed_nets.add(ref)

            for ref in seed_components:
                for net in comp_to_nets.get(ref, []):
                    seed_nets.add(net)

            # Determine agent domain to decide power net traversal
            is_power = any(kw in agent_name or kw in role for kw in ("power", "regulator", "battery", "supply", "charger"))

            # Identify power/ground nets to exclude from BFS for non-power agents.
            # Without this filter, GND/VCC connect to ~80% of components, making
            # context slicing useless (the 3-hop BFS pulls in the entire board).
            power_gnd_nets = set()
            if not is_power:
                for net_name_candidate in net_to_comps:
                    n_upper = net_name_candidate.upper()
                    if any(kw in n_upper for kw in power_kw) or n_upper == "GND":
                        power_gnd_nets.add(net_name_candidate)

            # Traversal for 3 hops (BFS), skipping power/ground nets for non-power agents
            # Hop 1: Find all components connected directly to our seed nets
            hop1_components = set(seed_components)
            for net in seed_nets:
                if net in power_gnd_nets:
                    continue
                for ref in net_to_comps.get(net, []):
                    hop1_components.add(ref)

            # Hop 2: Find all nets connected to our Hop 1 components
            hop2_nets = set(seed_nets)
            for ref in hop1_components:
                for net in comp_to_nets.get(ref, []):
                    if net not in power_gnd_nets:
                        hop2_nets.add(net)

            # Hop 2: Find all components connected to our Hop 2 nets
            hop2_components = set(hop1_components)
            for net in hop2_nets:
                if net in power_gnd_nets:
                    continue
                for ref in net_to_comps.get(net, []):
                    hop2_components.add(ref)

            # Hop 3: Find all nets connected to our Hop 2 components
            hop3_nets = set(hop2_nets)
            for ref in hop2_components:
                for net in comp_to_nets.get(ref, []):
                    if net not in power_gnd_nets:
                        hop3_nets.add(net)

            # Hop 3: Find all components connected to our Hop 3 nets
            hop3_components = set(hop2_components)
            for net in hop3_nets:
                if net in power_gnd_nets:
                    continue
                for ref in net_to_comps.get(net, []):
                    hop3_components.add(ref)

            # Domain-specific inclusions
            domain_refs = set()
            components_list = self.parsed_data.get("components", [])

            is_connectivity = any(kw in agent_name or kw in role for kw in ("i2c", "spi", "connectivity", "digital", "interface", "bus"))
            is_rf = any(kw in agent_name or kw in role for kw in ("rf", "antenna", "signal", "wireless", "impedance"))
            is_thermal = any(kw in agent_name or kw in role for kw in ("thermal", "temperature", "heat", "dissipation"))

            for c in components_list:
                ref = c.get("reference", "")
                ctype = c.get("component_type", "unknown")

                if is_power and ctype in ("regulator", "power_ic", "capacitor", "inductor", "resistor_jumper"):
                    domain_refs.add(ref)
                elif is_connectivity and ctype in ("ic", "microcontroller", "connector_testpoint", "resistor"):
                    domain_refs.add(ref)
                elif is_rf and ctype in ("rf_ic", "inductor", "capacitor", "crystal_oscillator", "connector_testpoint"):
                    domain_refs.add(ref)
                elif is_thermal and ctype in ("ic", "regulator", "power_ic", "transistor"):
                    domain_refs.add(ref)

            sliced_refs = hop3_components.union(domain_refs)
            # Remove mechanical/decorative components from the active sliced scope
            sliced_refs = {
                ref for ref in sliced_refs
                if next((c.get("component_type") for c in components_list if c.get("reference") == ref), None) != "mechanical"
            }

            total_count = len(components_list)
            sliced_count = len(sliced_refs)
            logger.info(
                f"  [{agent_def.get('agent_name')}] Precision Slicing Active: "
                f"Pruned board components from {total_count} to {sliced_count} "
                f"({round(sliced_count / max(total_count, 1) * 100, 1)}% of scope)"
            )

        for req in context_requests:
            kind = req.get("kind")
            ref = req.get("ref", "")
            
            if kind == "domain" and ref == "components":
                all_components = self.parsed_data.get("components", [])
                if sliced_refs is not None:
                    extracted["components"] = [c for c in all_components if c.get("reference") in sliced_refs]
                else:
                    extracted["components"] = all_components
            elif kind == "domain" and ref == "nets":
                extracted["nets"] = self.parsed_data.get("nets", [])
            elif kind == "domain" and ref == "power_nets":
                extracted["power_nets"] = [
                    n for n in self.parsed_data.get("nets", [])
                    if any(kw in n.get("name", "").upper() for kw in power_kw)
                ]
            elif kind == "component":
                comp = next(
                    (c for c in self.parsed_data.get("components", []) if c.get("reference") == ref),
                    None,
                )
                if comp:
                    extracted.setdefault("components", []).append(comp)
                else:
                    logger.warning(f"Context chunk requested but component ref '{ref}' not found in parsed board data.")
                    raise ValueError(f"Unresolved component chunk requested: {ref}")
            elif kind == "net":
                net = next(
                    (n for n in self.parsed_data.get("nets", []) if n.get("name") == ref or str(n.get("code")) == ref),
                    None,
                )
                if net:
                    extracted.setdefault("nets", []).append(net)
                else:
                    logger.warning(f"Context chunk requested but net ref '{ref}' not found in parsed board data.")
                    raise ValueError(f"Unresolved net chunk requested: {ref}")

        ordered_extracted = {}
        pruned_net_to_comps = {}
        pruned_comp_to_nets = {}
        
        if sliced_refs is not None:
            for net_name, comps in net_to_comps.items():
                filtered_comps = [c for c in comps if c in sliced_refs]
                if filtered_comps:
                    pruned_net_to_comps[net_name] = filtered_comps
            for c, nets in comp_to_nets.items():
                if c in sliced_refs:
                    pruned_comp_to_nets[c] = nets
            ordered_extracted["net_connectivity"] = pruned_net_to_comps
            ordered_extracted["component_nets"] = pruned_comp_to_nets
        else:
            ordered_extracted["net_connectivity"] = net_to_comps
            ordered_extracted["component_nets"] = comp_to_nets

        for key in ["power_nets", "nets", "components"]:
            if key in extracted:
                ordered_extracted[key] = extracted[key]
        for key, value in extracted.items():
            if key not in ordered_extracted:
                ordered_extracted[key] = value

        text = json.dumps(ordered_extracted, indent=2)
        if len(text) > CONTEXT_CHAR_LIMIT:
            raise ValueError(f"Oversized context payload: {len(text)} chars exceeds {CONTEXT_CHAR_LIMIT}")
        return text

    def _build_memory_context(
        self, agent_name: str, memory: dict, memory_layer: Optional[Any] = None, scope_refs: Optional[set] = None
    ) -> str:
        """Injects pass history, must_covers, and feedbacks into the agent's task description."""
        if memory.get("iteration", 0) == 0:
            return ""
        parts: List[str] = []

        if memory_layer is not None:
            history_ctx = memory_layer.build_agent_context(agent_name, scope_refs)
            if history_ctx:
                parts.append(history_ctx)
        else:
            prev = memory.get("all_agent_results", {}).get(agent_name)
            if prev:
                prev_summary = {
                    "status":          prev.get("status"),
                    "severity":        prev.get("severity"),
                    "issues":          prev.get("issues", [])[:5],
                    "recommendations": prev.get("recommendations", [])[:5],
                }
                parts.append(
                    f"YOUR PREVIOUS FINDINGS (iteration {memory['iteration']}):\n"
                    + json.dumps(prev_summary, indent=2)
                )

        if memory.get("validator_feedback_history"):
            last_fb = memory["validator_feedback_history"][-1]

            # Blacklist proven hallucinations
            disputed_refs: set = set()
            for fb in memory["validator_feedback_history"]:
                for h in fb.get("hallucinations", []):
                    if isinstance(h, dict):
                        disputed_refs.add(h.get("claimed_ref", ""))
            if disputed_refs:
                parts.append(
                    "DISPUTED FINDINGS — validator proved these FALSE. Do NOT repeat them:\n"
                    + "\n".join(f"  • {r}" for r in sorted(disputed_refs))
                )

            must_cover = last_fb.get("must_cover", [])
            if must_cover:
                parts.append(
                    "COMPONENTS THAT MUST BE ANALYZED — MANDATORY VALIDATOR DIRECTIVE:\n"
                    + ", ".join(must_cover)
                )

            feedbacks = last_fb.get("feedback", [])
            relevant  = [f for f in feedbacks if agent_name in f]
            if relevant:
                parts.append("VALIDATOR FEEDBACK DIRECTED AT YOU:\n" + "\n".join(f"  • {f}" for f in relevant))
            elif feedbacks:
                parts.append("GENERAL VALIDATOR FEEDBACK:\n" + "\n".join(f"  • {f}" for f in feedbacks[:6]))

        if memory.get("known_critical_issues"):
            parts.append(
                "CRITICAL ISSUES FROM OTHER AGENTS:\n"
                + "\n".join(
                    f"  • {i.get('description', i) if isinstance(i, dict) else i}"
                    for i in memory["known_critical_issues"][:8]
                )
            )

        if not parts:
            return ""
        return "\n\n" + "\n\n".join(parts)

    def _get_agent_scope_refs(self, agent_def: dict) -> set:
        scope: set = set()
        for req in agent_def.get("context_requests", []):
            if isinstance(req, dict) and req.get("kind") == "component":
                scope.add(req.get("ref", ""))
        return scope

    def _validate_agent_output(
        self, agent_name: str, result: dict, agent_def: dict
    ) -> tuple:
        per_ref    = result.get("per_ref_verdicts", [])
        status     = result.get("status", "no_issue")
        issues     = result.get("issues", [])

        if len(per_ref) == 0:
            return result, "RETRY_EMPTY_COVERAGE"

        scope_refs = self._get_agent_scope_refs(agent_def)
        scope_size = len(scope_refs)
        covered    = len(per_ref)
        if scope_size > 0 and covered < 0.5 * scope_size:
            if status == "no_issue" and len(issues) == 0:
                result = dict(result)
                result["coverage_warning"] = "LOW_COVERAGE_CLEAN"
                return result, "LOW_COVERAGE_CLEAN"

        return result, None

    def _log_agent_findings(self, agent_name: str, result: dict) -> None:
        sev    = result.get("severity", "none").upper()
        status = result.get("status", "?").upper()
        issues = result.get("issues", [])
        recs   = result.get("recommendations", [])

        lines = [f"[{agent_name}] ── FINDINGS ({'─'*30})"]
        lines.append(f"[{agent_name}]   Status: {status} | Severity: {sev}")

        if issues:
            lines.append(f"[{agent_name}]   Issues ({len(issues)}):")
            for i, iss in enumerate(issues, 1):
                targets = iss.get("targets", []) if isinstance(iss, dict) else []
                ref    = ", ".join([t.get("ref", "?") for t in targets]) if targets else "?"
                desc   = iss.get("issue", "") if isinstance(iss, dict) else str(iss)
                impact = iss.get("impact", "") if isinstance(iss, dict) else ""
                lines.append(f"[{agent_name}]     {i}. [{ref}] {desc}")
                lines.append(f"[{agent_name}]        Impact: {impact}")
        else:
            lines.append(f"[{agent_name}]   No issues found.")

        if recs:
            lines.append(f"[{agent_name}]   Recommendations ({len(recs)}):")
            for i, rec in enumerate(recs, 1):
                targets = rec.get("targets", []) if isinstance(rec, dict) else []
                ref  = ", ".join([t.get("ref", "?") for t in targets]) if targets else "?"
                text = rec.get("recommendation", "") if isinstance(rec, dict) else str(rec)
                lines.append(f"[{agent_name}]     {i}. [{ref}] {text}")

        lines.append(f"[{agent_name}] {'─'*50}")
        for line in lines:
            logger.debug(line)

    @staticmethod
    def _register_agent_defs(memory: Optional[dict], agent_defs: List[dict]) -> dict:
        """Persist all run-scoped agent definitions, including dynamically focused agents."""
        if memory is None:
            return {
                agent_def.get("agent_name"): dict(agent_def)
                for agent_def in agent_defs
                if agent_def.get("agent_name")
            }
        registry = memory.setdefault("agent_registry", {})
        for agent_def in agent_defs:
            agent_name = agent_def.get("agent_name")
            if agent_name:
                registry[agent_name] = dict(agent_def)
        return registry

    @staticmethod
    def _supersede_active_reports(
        memory: Optional[dict], agent_names: List[str], iteration: int
    ) -> None:
        """Remove stale reports before rerun so failures cannot leave old facts active."""
        if memory is None:
            return
        active = memory.setdefault("all_agent_results", {})
        archive = memory.setdefault("superseded_agent_results", {})
        for agent_name in agent_names:
            prior = active.pop(agent_name, None)
            if not prior:
                continue
            superseded = dict(prior)
            superseded["report_status"] = "superseded"
            superseded["superseded_iteration"] = iteration
            archive.setdefault(agent_name, []).append(superseded)

    def run(
        self,
        agents_to_rerun:      Optional[List[str]]      = None,
        updated_instructions: Optional[Dict[str, str]] = None,
        memory:               Optional[dict]           = None,
        iteration:            int                      = 1,
        memory_layer:         Optional[Any]            = None,
        forced_agents:        Optional[List[dict]]     = None,
    ) -> None:
        with open(self.manifest_path, 'r', encoding='utf-8') as f:
            manifest = json.load(f)

        manifest_agents = manifest.get("dynamic_agents_to_spawn", [])
        registry = self._register_agent_defs(memory, manifest_agents)
        if forced_agents:
            if memory is None:
                for agent_def in forced_agents:
                    if agent_def.get("agent_name"):
                        registry[agent_def["agent_name"]] = dict(agent_def)
            else:
                registry = self._register_agent_defs(memory, forced_agents)
        all_agents = list(registry.values())
        if not all_agents:
            logger.warning("Manifest has no agents!")
            return

        if agents_to_rerun is not None:
            targets = [a for a in all_agents if a.get("agent_name") in agents_to_rerun]
            skipped = [a["agent_name"] for a in all_agents if a.get("agent_name") not in agents_to_rerun]
            logger.info(f"Re-running: {[a['agent_name'] for a in targets]}")
            logger.debug(f"Skipping stable: {skipped}")
        else:
            targets = all_agents
            logger.info(f"Running all {len(targets)} agents in parallel batches of {MAX_CONCURRENT_AGENTS}...")

        if forced_agents:
            existing_names = {a.get("agent_name") for a in targets}
            for fa in forced_agents:
                if fa.get("agent_name") not in existing_names:
                    targets.append(fa)
                    existing_names.add(fa["agent_name"])
                    logger.info(f"  + Forced agent added: {fa['agent_name']}")

        if not targets:
            logger.info("No agents to run.")
            return

        self._supersede_active_reports(
            memory,
            [agent_def.get("agent_name", "") for agent_def in targets],
            iteration,
        )

        token_counts: Dict[str, int] = {}

        # Batch execution
        for batch_idx, batch_start in enumerate(range(0, len(targets), MAX_CONCURRENT_AGENTS)):
            batch       = targets[batch_start : batch_start + MAX_CONCURRENT_AGENTS]
            batch_names = [a["agent_name"] for a in batch]
            logger.info(f"  Batch {batch_idx + 1}: {batch_names}")

            crew_agents = []
            crew_tasks  = []
            task_names  = []

            for agent_def in batch:
                agent_name = agent_def.get("agent_name", "unknown_agent")
                role       = agent_def.get("role",       "PCB Expert")
                goal       = agent_def.get("goal",       "Analyze PCB data")
                reqs       = agent_def.get("context_requests", [])

                try:
                    context = self._extract_context(reqs, agent_def)
                except ValueError as ve:
                    logger.error(f"  [{agent_name}] Planning failure: {ve}")
                    if memory is not None:
                        with self._memory_lock:
                            memory.setdefault("failed_agents", {})[agent_name] = {"error": str(ve), "iteration": iteration}
                    continue

                scope_refs = self._get_agent_scope_refs(agent_def)
                memory_ctx = self._build_memory_context(agent_name, memory, memory_layer, scope_refs) if memory else ""

                strategic_correction = ""
                if updated_instructions and agent_name in updated_instructions:
                    instr = updated_instructions[agent_name]
                    strategic_correction = (
                        "\n\n── STRATEGIC ENGINEER CORRECTION (MANDATORY) ──\n"
                        + instr
                        + "\n── END CORRECTION ──"
                    )


                assignment_id = hashlib.sha256(f"{agent_name}_{iteration}_{sorted(scope_refs)}".encode()).hexdigest()[:8]
                assigned_refs_str = ", ".join(sorted(scope_refs)) if scope_refs else "ALL"

                task_desc = f"""You are a {role} in a safety-critical PCB analysis system.
GOAL: {goal}

PCB DATA:
{context}
{memory_ctx}{strategic_correction}

ASSIGNMENT:
You are assigned to evaluate the following components/nets: {assigned_refs_str}
Your assignment ID is: {assignment_id}

ANALYSES RULES:
1. Cite EXACT component refs (U1, R3) or net names from the board data using the TargetDef schema.
2. Deduplicate I2C/SPI topology claims (they are correct, do not flag as conflicts).
3. Exclude low-value resistor claims unless outside typical tolerances.
4. per_ref_verdicts must contain a verdict ('reviewed_clean', 'finding', 'unable_to_assess') for EVERY assigned ref.
5. DO NOT recommend adding termination/impedance-matching resistors to series AC-coupling capacitors (e.g., 22pF, 100nF). They block DC and carry RF, and shunt loading them degrades high-frequency performance.
6. DO NOT flag impedance mismatches on DC power switching MOSFETs (e.g., SOT-23 P-channel MOSFETs like Q1-Q5). They only carry DC current to enable rails, so high-frequency signal integrity rules do not apply.
7. DO NOT flag unused microcontroller/IC GPIO pins as high-severity issues. Leaving unused GPIOs unconnected is standard healthy practice unless they are vital pins (e.g., Clocks, Reset, Power).
Your agent_name in the output must be exactly: {agent_name}

OUTPUT FORMAT:
Respond ONLY with a valid JSON object matching the AgentReport schema. No fences.
{{
  "agent_name": "{agent_name}",
  "assignment_id": "{assignment_id}",
  "status": "issue_found" or "no_issue",
  "severity": "high", "medium", "low", or "none",
  "chain_of_thought_reasoning": "step-by-step audit",
  "issues": [{{"issue": "...", "targets": [{{"kind": "component", "ref": "U1"}}], "impact": "..."}}],
  "recommendations": [{{"recommendation": "...", "targets": [{{"kind": "component", "ref": "U1"}}]}}],
  "per_ref_verdicts": [{{"ref": "U1", "verdict": "reviewed_clean"}}]
}}"""

                c_agent = Agent(
                    role=role,
                    goal=goal,
                    backstory="You are a specialist PCB engineer with deep domain expertise.",
                    llm=self.llm,
                    verbose=self.debug_mode,
                )
                c_task = Task(
                    description=task_desc,
                    expected_output=f"A raw JSON object for {agent_name}.",
                    agent=c_agent,
                )
                crew_agents.append(c_agent)
                crew_tasks.append(c_task)
                task_names.append(agent_name)

                prompt_hash = hashlib.sha256(task_desc.encode('utf-8')).hexdigest()[:12]
                if LOG_RAW_PROMPTS:
                    logger.debug(f"[{agent_name}] RAW PROMPT:\n{task_desc}")
                else:
                    logger.info(f"  [{agent_name}] Prompt Hash: {prompt_hash} | Length: {len(task_desc)} chars | Assignment: {assignment_id}")

            # Run batch
            def _run_single_agent(c_agent, c_task, agent_name, agent_def):
                def _kickoff_and_parse(task, retry_instruction: str = "") -> tuple:
                    _task = task
                    if retry_instruction:
                        from crewai import Task as _Task
                        _task = _Task(
                            description=task.description + retry_instruction,
                            expected_output=task.expected_output,
                            agent=task.agent,
                        )
                    crew = Crew(agents=[c_agent], tasks=[_task], verbose=self.debug_mode)
                    crew_output = crew_kickoff_with_retry(crew, max_retries=5, base_wait=10.0)
                    task_out    = crew_output.tasks_output[0]
                    rd          = parse_raw_output(task_out.raw)

                    # Schema validation
                    AgentReport(**rd)
                    rd["agent_name"] = agent_name

                    # Estimated tokens
                    prompt_tokens = "unknown"
                    completion_tokens = "unknown"
                    try:
                        usage = getattr(crew_output, "token_usage", None)
                        if usage:
                            if isinstance(usage, dict):
                                prompt_tokens = usage.get("prompt_tokens", "unknown")
                                completion_tokens = usage.get("completion_tokens", "unknown")
                            else:
                                prompt_tokens = getattr(usage, "prompt_tokens", "unknown")
                                completion_tokens = getattr(usage, "completion_tokens", "unknown")
                    except Exception:
                        pass
                    return rd, prompt_tokens, completion_tokens

                try:
                    result_dict, prompt_tokens, completion_tokens = _kickoff_and_parse(c_task)
                except ValueError as parse_err:
                    logger.warning(f"  [{agent_name}] schema validation failed — retrying with schema feedback: {parse_err}")
                    retry_instr = (
                        "\n\nMANDATORY RETRY:\n"
                        f"Your previous response failed schema validation: {parse_err}\n"
                        "Keep reasoning brief, fix the schema errors, and output ONLY a raw JSON object."
                    )
                    try:
                        result_dict, prompt_tokens, completion_tokens = _kickoff_and_parse(c_task, retry_instr)
                    except ValueError as parse_err_2:
                        logger.error(f"  [{agent_name}] retry failed again, quarantining output.")
                        result_dict = {
                            "agent_name": agent_name,
                            "assignment_id": "FAILED",
                            "status": "no_issue",
                            "severity": "none",
                            "chain_of_thought_reasoning": "FAILED PARSING",
                            "issues": [],
                            "recommendations": [],
                            "per_ref_verdicts": []
                        }
                        prompt_tokens = "unknown"
                        completion_tokens = "unknown"

                result_dict, warning = self._validate_agent_output(agent_name, result_dict, agent_def)

                if warning == "RETRY_EMPTY_COVERAGE":
                    logger.warning(f"  [{agent_name}] empty coverage — retrying with coverage warning")
                    retry_instr = "\n\nMANDATORY RETRY: You must populate per_ref_verdicts list."
                    result_dict, prompt_tokens, completion_tokens = _kickoff_and_parse(c_task, retry_instr)
                    result_dict, warning2 = self._validate_agent_output(agent_name, result_dict, agent_def)
                    if warning2 == "RETRY_EMPTY_COVERAGE":
                        raise ValueError(f"Agent '{agent_name}' failed to populate coverage.")

                return agent_name, result_dict, prompt_tokens, completion_tokens

            futures = {}
            with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS) as pool:
                for c_agent, c_task, agent_name, agent_def in zip(
                    crew_agents, crew_tasks, task_names, batch
                ):
                    futures[pool.submit(_run_single_agent, c_agent, c_task, agent_name, agent_def)] = agent_name

            for fut in as_completed(futures):
                agent_name  = futures[fut]
                report_path = os.path.join(self.reports_dir, f"{agent_name}.json")
                iter_path   = os.path.join(self.reports_dir, f"{agent_name}_iter{iteration}.json")
                try:
                    agent_name, result_dict, prompt_tokens, completion_tokens = fut.result(timeout=180)
                    result_dict["report_status"] = "active"
                    result_dict["report_iteration"] = iteration

                    atomic_write_json(report_path, result_dict)
                    atomic_write_json(iter_path, result_dict)

                    total_tokens = "unknown"
                    if isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
                        total_tokens = prompt_tokens + completion_tokens
                        token_counts[agent_name] = total_tokens
                    
                    if self.tracer is not None:
                        self.tracer.log({
                            "event_type": "agent_execution",
                            "agent_name": agent_name,
                            "iteration": iteration,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "total_tokens": total_tokens
                        })

                    logger.info(f"  ✓ {agent_name} | {result_dict.get('severity','?').upper()} | {len(result_dict.get('issues', []))} issue(s)")
                    self._log_agent_findings(agent_name, result_dict)

                    if memory is not None:
                        with self._memory_lock:
                            memory.setdefault("all_agent_results", {})[agent_name] = result_dict
                    if memory_layer is not None:
                        memory_layer.record(agent_name, result_dict, iteration)

                except Exception as e:
                    logger.error(f"  ✗ {agent_name} failed: {e}")
                    if memory is not None:
                        with self._memory_lock:
                            memory.setdefault("failed_agents", {})[agent_name] = {"error": str(e), "iteration": iteration}

        logger.info("All agents complete.")
