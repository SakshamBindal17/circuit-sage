import os
import re
import json
import logging
from dataclasses import dataclass, field
from typing import Any, List, Dict, Literal, Optional, Set
from pydantic import BaseModel, Field
from crewai import Agent, Task, Crew, LLM

from kicad_agent.utils.crew_helpers import crew_kickoff_with_retry
from kicad_agent.utils.file_io import atomic_write_json

logger = logging.getLogger("StrategicEngineer")

_CREW_VERBOSE     = os.getenv("CREWAI_VERBOSE", "false").lower() == "true"
REPORT_CHAR_LIMIT = 45000   # ~11K tokens; sufficient for 8+ agents without truncation


# ── Schemas (imported from centralized registry) ──────────────────────────────
from kicad_agent.core.schemas import (
    IssueEntry, IssueSummary,
    ConflictEntry, ConflictReport,
    StrategicReport, IterationPlan,
)


# ── Strategic Engineer ────────────────────────────────────────────────────────

class StrategicEngineer:
    def __init__(self, run_dir: str, model_name: str, debug_mode: bool = True):
        self.run_dir     = run_dir
        self.reports_dir = os.path.join(run_dir, "agent_reports")
        self.debug_mode  = debug_mode
        self.llm         = LLM(model=model_name, temperature=0.0)

    def _strip_verbose_fields(self, agent_results: dict) -> dict:
        """Remove fields SE doesn't need. Reduces context ~40% on typical boards.
        chain_of_thought_reasoning excluded — SE needs conclusions, not narration.
        Sending CoT also biases SE toward weighting agents by how confidently they
        narrated their reasoning rather than the factual content of their findings."""
        stripped = {}
        for agent_name, result in agent_results.items():
            stripped[agent_name] = {
                "agent_name":          result.get("agent_name"),
                "status":              result.get("status"),
                "severity":            result.get("severity"),
                "issues":              result.get("issues", []),
                "recommendations":     result.get("recommendations", []),
                "per_ref_verdicts":    result.get("per_ref_verdicts", []),
                "coverage_warning":    result.get("coverage_warning"),
            }
            if result.get("confidence_note"):
                stripped[agent_name]["confidence_note"] = result["confidence_note"][:200]
        return stripped

    def _find_conflict_candidates(self, stripped_results: dict) -> list:
        """
        Deterministic pre-check. Finds pairs of recommendations targeting the same
        component or net from different agents. Any target collision is treated as
        a potential conflict candidate for the LLM to verify, eliminating hardcoded word lists.
        """
        # Group recommendations by target component/net
        by_target: dict = {}
        for agent_name, result in stripped_results.items():
            for rec in result.get("recommendations", []):
                targets = rec.get("targets", [])
                if isinstance(targets, list):
                    for t in targets:
                        target = t.get("ref", "")
                        if target:
                            by_target.setdefault(target, []).append({
                                "agent":               agent_name,
                                "recommendation_dict": rec,
                                "target_dict":         t,
                            })

        candidates = []
        for target, recs in by_target.items():
            if len(recs) < 2:
                continue
            for i, rec_a in enumerate(recs):
                for rec_b in recs[i + 1:]:
                    if rec_a["agent"] != rec_b["agent"]:
                        # Deterministic consensus check:
                        # Skip ONLY if recommendations are literally identical
                        str_a = rec_a["recommendation_dict"].get("recommendation", "").strip().lower()
                        str_b = rec_b["recommendation_dict"].get("recommendation", "").strip().lower()
                        if str_a == str_b:
                            logger.info(f"Consensus detected: Agents {rec_a['agent']} and {rec_b['agent']} both recommend exactly: '{str_a}' on {target}. Skipping conflict candidate.")
                            continue

                        candidates.append({
                            "target":  rec_a.get("target_dict", {}),
                            "agent_a": rec_a["agent"],
                            "rec_a":   rec_a["recommendation_dict"],
                            "agent_b": rec_b["agent"],
                            "rec_b":   rec_b["recommendation_dict"],
                        })
        return candidates

    def _gather_reports(self, include_cot: bool = True, memory: Optional[dict] = None) -> str:
        """Build the combined agent-reports string.

        Prefers in-memory data (memory["all_agent_results"]) which is always the
        current best state for every agent — stable agents carry their last result,
        re-run agents have their fresh result.  Falls back to disk only on the first
        iteration (when memory is empty) or if no in-memory data exists.
        """
        combined: dict = {}

        if memory is not None:
            # ── In-memory path (preferred) ─────────────────────────────────
            for agent_name, data in memory.get("all_agent_results", {}).items():
                d = dict(data)
                if not include_cot:
                    d.pop("chain_of_thought_reasoning", None)
                combined[agent_name] = d
        else:
            # ── Disk fallback (first iteration only) ───────────────────────
            if not os.path.exists(self.reports_dir):
                return "{}"
            for fn in sorted(os.listdir(self.reports_dir)):
                # Skip iter-suffix copies (e.g. agent_name_iter1.json) to avoid duplicates
                if not fn.endswith(".json") or "_iter" in fn:
                    continue
                try:
                    with open(os.path.join(self.reports_dir, fn), 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if not include_cot:
                        data.pop("chain_of_thought_reasoning", None)
                    combined[fn.replace(".json", "")] = data
                except Exception as e:
                    logger.error(f"Failed to read {fn}: {e}")

        text = json.dumps(combined, indent=2)
        if len(text) > REPORT_CHAR_LIMIT:
            logger.debug(f"Reports truncated: {len(text)} → {REPORT_CHAR_LIMIT} chars")
            text = text[:REPORT_CHAR_LIMIT] + "\n... [truncated]"
        return text

    # ── Debug block logger ────────────────────────────────────────────────

    def _log_strategic_report(self, result: dict) -> None:
        agg = result.get("aggregated_summary", {})
        cr  = result.get("conflict_report", {})

        logger.debug("[SE] ── AGGREGATED FINDINGS " + "─" * 30)
        for label, key in [("CRITICAL", "critical_issues"), ("MEDIUM", "medium_issues"), ("LOW", "low_issues")]:
            issues = agg.get(key, [])
            if issues:
                logger.debug(f"[SE]   {label} ({len(issues)}):")
                for iss in issues:
                    targets = iss.get("targets", []) if isinstance(iss, dict) else []
                    ref   = targets[0].get("ref", "?") if targets else "?"
                    desc  = iss.get("description", str(iss)) if isinstance(iss, dict) else str(iss)
                    agent = iss.get("source_agent", "") if isinstance(iss, dict) else ""
                    logger.debug(f"[SE]     [{ref}] {desc}  ({agent})")

        if agg.get("dedup_notes"):
            logger.debug(f"[SE]   Dedup: {agg['dedup_notes']}")

        logger.debug(f"[SE] ── CONFLICTS (detected={cr.get('conflict_detected', False)}) " + "─" * 20)
        for c in cr.get("conflicts", []):
            if isinstance(c, dict):
                logger.debug(f"[SE]   ⚡ [{c.get('conflict_type','?')}] {c.get('description','')}")
                targets = c.get('targets', [])
                refs = [t.get('ref', '') for t in targets]
                logger.debug(f"[SE]      Agents: {c.get('agents_involved',[])} | Refs: {refs}")
                logger.debug(f"[SE]      Resolution: {c.get('resolution','')}")
        logger.debug("[SE] " + "─" * 55)

    # ── Core methods ──────────────────────────────────────────────────────

    def aggregate_and_detect_conflicts(self, memory: Optional[dict] = None) -> dict:
        # Strip chain_of_thought before sending to SE — reduces context ~40% and
        # prevents SE from biasing toward narrative confidence over factual content.
        all_results = memory.get("all_agent_results", {}) if memory else {}
        stripped    = self._strip_verbose_fields(all_results) if all_results else {}

        # Deterministic pre-check: find conflict candidates before any LLM call
        candidates = self._find_conflict_candidates(stripped)

        reports   = self._gather_reports(include_cot=False, memory=memory)
        iteration = memory.get("iteration", 0) if memory else 0

        prior_ctx = ""
        if memory and memory.get("conflicts_history"):
            all_cr = memory["conflicts_history"]
            prior_ctx = "\nCONFLICT HISTORY ACROSS ALL ITERATIONS:\n"
            for i, cr in enumerate(all_cr, 1):
                entries = cr.get("conflicts", [])
                if entries:
                    descs = [
                        c.get("description", "") if isinstance(c, dict) else str(c)
                        for c in entries
                    ]
                    prior_ctx += f"  Iteration {i} ({len(descs)} conflict(s)):\n"
                    for d in descs:
                        prior_ctx += f"    • {d}\n"
                else:
                    prior_ctx += f"  Iteration {i}: no conflicts detected.\n"
            prior_ctx += (
                "\nFor each conflict above: check if still active or resolved in current agent reports. "
                "Do NOT re-raise conflicts that are clearly resolved. Flag only NEW or persisting ones.\n"
            )

        agent = Agent(
            role="Senior PCB System Architect",
            goal=(
                "Coordinate a multi-agent PCB analysis team: aggregate all findings, "
                "deduplicate cross-agent reports, classify by severity, and detect all 4 types of conflicts."
            ),
            backstory=(
                "You are a Senior PCB System Architect with 20+ years coordinating multi-disciplinary "
                "engineering teams. You see the full system picture and resolve contradictions between specialists."
            ),
            llm=self.llm,
            verbose=_CREW_VERBOSE,
        )

        forced_note = ""
        if memory and memory.get("forced_agents_last_iter"):
            forced = memory["forced_agents_last_iter"]
            forced_note = (
                f"\nFOCUSED AGENTS (spawned specifically for stuck components — treat their findings as authoritative):\n"
                + "\n".join(f"  • {n}" for n in forced)
                + "\nThese agents had dedicated single-component context. Do NOT downgrade or skip their findings.\n"
            )

        # Conflict section: only pass candidates to LLM to confirm/dismiss
        if candidates:
            conflict_task_section = (
                "\n\n2. CONFLICT DETECTION\n"
                "The following candidate conflicts were pre-identified by deterministic analysis.\n"
                "For each: confirm ('confirmed') or dismiss ('dismissed') with one-sentence reason.\n"
                "Do NOT generate additional conflicts beyond these candidates.\n\n"
                "CRITICAL RULE FOR CONFIRMING CONFLICTS:\n"
                "- Dismiss ('dismissed') any candidate if the recommendations are complementary, harmonious, or suggest similar optimizations (e.g. both recommend decoupling, both recommend shortening trace lengths, or both recommend pull-ups).\n"
                "- Confirm ('confirmed') ONLY if there is a direct, irreconcilable logical or physical contradiction (e.g. Agent A says 'tie pin to VDD' and Agent B says 'tie pin to GND', or Agent A says 'add 10k resistor' and Agent B says 'do not add resistor').\n\n"
                "CONFLICT CANDIDATES:\n"
                + json.dumps(candidates, indent=2)
            )
        else:
            conflict_task_section = (
                "\n\n2. CONFLICT DETECTION\n"
                "No candidate conflicts were found by deterministic analysis.\n"
                "Set conflict_detected=false, conflicts=[]."
            )

        task = Task(
            description=f"""You are coordinating a multi-agent PCB analysis. Iteration: {iteration + 1}

SUB-AGENT REPORTS (chain_of_thought stripped — use issues[] and recommendations[] only):
{reports}
{prior_ctx}{forced_note}
YOUR TASKS:

1. AGGREGATION
   SOURCE RULE (mandatory): `issues[]` is the ONLY authoritative source of each agent's findings
   for the current iteration. If something appears in chain_of_thought but not in issues[], treat
   it as background context, not a current finding.

   Merge all issues[] entries. Deduplicate (same issue on same component from multiple agents →
   keep once, note source in dedup_notes). Classify: critical (safety/functional risk), medium
   (reliability), low (informational). Every entry must specify targets (using the exact TargetDef schema: kind, ref) and source_agent.
{conflict_task_section}

Think carefully. Output as JSON.""",
            expected_output=(
                "A complete strategic report with aggregated_summary (critical_issues, medium_issues, "
                "low_issues each with description/targets/source_agent/severity, plus dedup_notes) "
                "and conflict_report (conflict_detected bool, conflicts list with type/description/agents/"
                "targets/resolution/recommendations, overall_reasoning, recommended_actions)."
            ),
            agent=agent,
            output_pydantic=StrategicReport,
        )

        crew = Crew(agents=[agent], tasks=[task], verbose=_CREW_VERBOSE)
        logger.info("StrategicEngineer: aggregating + conflict detection...")

        try:
            result = crew_kickoff_with_retry(crew)
            if result.pydantic:
                res_dict = result.pydantic.model_dump()
            else:
                res_dict = json.loads(result.raw)

            # ── Remove false conflicts (all involved agents reported no_issue) ─
            if res_dict.get("conflict_report", {}).get("conflicts"):
                all_results = memory.get("all_agent_results", {}) if memory else {}
                filtered_conflicts = []
                for c in res_dict["conflict_report"]["conflicts"]:
                    involved = c.get("agents_involved", [])
                    if all(
                        all_results.get(a, {}).get("status") == "no_issue"
                        for a in involved if a
                    ):
                        logger.debug(
                            f"[SE] Dropping false conflict (all agents no_issue): "
                            f"{c.get('description','')[:80]}"
                        )
                        continue
                    if not c.get("description", "").strip():
                        continue
                    filtered_conflicts.append(c)
                res_dict["conflict_report"]["conflicts"] = filtered_conflicts
                res_dict["conflict_report"]["conflict_detected"] = len(filtered_conflicts) > 0

            agg = res_dict.get("aggregated_summary", {})
            cr  = res_dict.get("conflict_report", {})
            logger.info(
                f"Strategic: critical={len(agg.get('critical_issues',[]))} | "
                f"medium={len(agg.get('medium_issues',[]))} | "
                f"low={len(agg.get('low_issues',[]))} | "
                f"conflicts={len(cr.get('conflicts',[]))}"
            )
            self._log_strategic_report(res_dict)

            atomic_write_json(os.path.join(self.run_dir, "strategic_report.json"), res_dict)
            return res_dict

        except Exception as e:
            logger.error(f"aggregate_and_detect_conflicts failed: {e}")
            return {}

    def _load_manifest_scope(self, memory: Optional[dict] = None) -> dict:
        """Returns run-scoped {agent_name: component_refs}, including focused agents."""
        manifest_path = os.path.join(self.run_dir, "agent_manifest.json")
        agent_defs = {}
        try:
            if os.path.exists(manifest_path):
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    manifest = json.load(f)
                for agent_def in manifest.get("dynamic_agents_to_spawn", []):
                    if agent_def.get("agent_name"):
                        agent_defs[agent_def["agent_name"]] = agent_def
            for name, agent_def in (memory or {}).get("agent_registry", {}).items():
                if name:
                    agent_defs[name] = agent_def

            scope = {}
            for agent_def in agent_defs.values():
                name  = agent_def.get("agent_name", "")
                refs  = set()
                # New schema (preferred): structured dicts with kind/ref
                for req in agent_def.get("context_requests", []):
                    if isinstance(req, dict) and req.get("kind") == "component":
                        refs.add(req.get("ref", ""))
                # Old schema (fallback): flat strings like "component_U1"
                if not refs:
                    for chunk in agent_def.get("required_context_chunks", []):
                        if chunk.startswith("component_"):
                            refs.add(chunk[len("component_"):])
                if name:
                    scope[name] = refs
            return scope
        except Exception as e:
            logger.error(f"_load_manifest_scope failed: {e}")
            return {}

    def _is_stuck(self, agent_name: str, ref: str, memory: dict) -> bool:
        """
        Returns True if the same ref appeared in must_cover in the last 2 consecutive
        iterations AND the agent attempted it (ref in per_ref_verdicts) both times.

        NOTE — ordering: must_cover_history is appended AFTER decide_rerun() is called
        (at the very end of the iteration in main.py). On iteration N, this method
        therefore reads history entries from iterations [N-2, N-1] — one behind by design.
        This gives the agent one extra iteration of grace before escalating to reassignment.
        """
        history = memory.get("validator_feedback_history", [])
        if len(history) < 2:
            return False

        in_latest = ref in history[-1].get("must_cover", [])
        in_prev   = ref in history[-2].get("must_cover", [])

        if not (in_latest and in_prev):
            return False

        def agent_attempted_ref(iter_idx: int) -> bool:
            """Check must_cover_history to see if the agent attempted this ref.

            must_cover_history is populated at the end of each iteration with
            per_ref_verdicts data (Fix 3/4), so it contains the real tracking.
            """
            mc_history = memory.get("must_cover_history", [])
            if not mc_history:
                return False
            # Convert negative index to valid absolute index
            abs_idx = len(mc_history) + iter_idx if iter_idx < 0 else iter_idx
            if abs_idx < 0 or abs_idx >= len(mc_history):
                return False
            entry = mc_history[abs_idx]
            agents_for_ref = entry.get("agents_attempted", {}).get(ref, [])
            return agent_name in agents_for_ref

        return agent_attempted_ref(-1) and agent_attempted_ref(-2)

    def _is_hallucination_stuck(self, agent_name: str, memory: dict) -> bool:
        """
        Returns True if `agent_name` produced hallucinations in
        HALLUCINATION_STUCK_THRESHOLD or more consecutive recent iterations.
        This prevents the system from endlessly re-running an agent that
        consistently hallucinates the same claim.
        """
        from kicad_agent.config import HALLUCINATION_STUCK_THRESHOLD
        history = memory.get("validator_feedback_history", [])
        if len(history) < HALLUCINATION_STUCK_THRESHOLD:
            return False

        consecutive_count = 0
        for entry in reversed(history):
            hallucinations = entry.get("hallucinations", [])
            agent_hallucinated = any(
                h.get("agent_name") == agent_name for h in hallucinations
            )
            if agent_hallucinated:
                consecutive_count += 1
            else:
                break  # streak broken

        return consecutive_count >= HALLUCINATION_STUCK_THRESHOLD

    def _route_reruns_python(
        self, validator_feedback: dict, memory: dict
    ) -> tuple:
        """
        Deterministic routing — no LLM.
        Returns (agents_to_rerun: list, reassignment_candidates: list).
        """
        agents_to_rerun: Set[str]   = set()
        reassignment_candidates     = []
        all_real_agents             = set(memory.get("all_agent_results", {}).keys())
        manifest_scope              = self._load_manifest_scope(memory)

        # Rule 1: any agent named in feedback strings → rerun
        for fb in validator_feedback.get("feedback", []):
            for agent_name in all_real_agents:
                if agent_name in fb:
                    agents_to_rerun.add(agent_name)

        # Rule 2: must_cover refs → find owning agent → rerun or reassign
        for ref in validator_feedback.get("must_cover", []):
            owners = [name for name, scope in manifest_scope.items() if ref in scope]
            for owner in owners:
                if self._is_stuck(owner, ref, memory):
                    reassignment_candidates.append({"agent": owner, "ref": ref})
                else:
                    agents_to_rerun.add(owner)
            # No owner → focused_agent spawning handled in main.py (unchanged)

        # Rule 3: failed agents from prior iteration → always rerun
        agents_to_rerun.update(memory.get("failed_agents", {}).keys())

        # Rule 4: hallucination circuit breaker — exclude agents with persistent hallucinations
        hallucination_exhausted = set()
        for agent_name in list(agents_to_rerun):
            if self._is_hallucination_stuck(agent_name, memory):
                hallucination_exhausted.add(agent_name)
                agents_to_rerun.discard(agent_name)
                logger.warning(
                    f"Circuit breaker: {agent_name} has persistent hallucinations "
                    f"across consecutive iterations — skipping rerun"
                )

        return list(agents_to_rerun), reassignment_candidates

    def _generate_instructions_llm(
        self,
        agents_to_rerun: list,
        reassignment_candidates: list,
        validator_feedback: dict,
        memory: dict,
    ) -> tuple:
        """
        Narrow LLM call — instruction text + reassignment decisions only.
        No full strategic report, no board data.
        Returns (updated_instructions: dict, uncoverable_components: list).
        """
        all_known = sorted(memory.get("all_agent_results", {}).keys())

        # Build per-agent feedback snippets
        feedbacks = validator_feedback.get("feedback", [])
        agent_feedbacks = {}
        for name in agents_to_rerun:
            relevant = [f for f in feedbacks if name in f]
            agent_feedbacks[name] = relevant

        # Extract hallucinations by agent to pass to LLM and inject programmatically
        hallucinations = validator_feedback.get("hallucinations", [])
        hallucinations_by_agent = {}
        for h in hallucinations:
            if isinstance(h, dict):
                agent_name = h.get("agent_name", "")
                if agent_name in agents_to_rerun:
                    claimed = h.get("claimed_ref") or h.get("ref") or "?"
                    verdict = h.get("verdict", "")
                    hallucinations_by_agent.setdefault(agent_name, []).append({
                        "claimed_ref": claimed,
                        "verdict": verdict
                    })

        must_cover_by_agent = {}
        for ref in validator_feedback.get("must_cover", []):
            # Only include refs not in reassignment (reassignment handled separately)
            reassign_refs = {r["ref"] for r in reassignment_candidates}
            if ref not in reassign_refs:
                # Find owning agents
                manifest_scope = self._load_manifest_scope(memory)
                for name in agents_to_rerun:
                    if ref in manifest_scope.get(name, set()):
                        must_cover_by_agent.setdefault(name, []).append(ref)

        prompt_data = {
            "agents_to_rerun":         agents_to_rerun,
            "agent_specific_feedback": agent_feedbacks,
            "hallucinations_by_agent": hallucinations_by_agent,
            "must_cover_by_agent":     must_cover_by_agent,
            "reassignment_candidates": reassignment_candidates,
            "all_known_agents":        all_known,
            "iteration":               memory.get("iteration", 0) + 1,
        }

        agent = Agent(
            role="Strategic PCB Analysis Engineer",
            goal="Write targeted re-run instructions and decide reassignment for stuck components.",
            backstory=(
                "You review QA audit results and determine which agents need corrective instructions. "
                "Be precise: cite exact component refs and net names."
            ),
            llm=self.llm,
            verbose=_CREW_VERBOSE,
        )

        task = Task(
            description=f"""Write corrective instructions for agents that need to re-run.

CONTEXT:
{json.dumps(prompt_data, indent=2)}

YOUR TASK:
1. For each agent in agents_to_rerun: write updated_instructions covering:
   - What the validator flagged (from agent_specific_feedback)
   - Any invalid/hallucinated references they cited along with suggested naming corrections (from hallucinations_by_agent)
   - Which must_cover components it needs to analyze (from must_cover_by_agent)
   - Be specific: cite component refs and net names
2. For reassignment_candidates: if an agent is truly stuck and a different agent would
   be more appropriate, mark the component as uncoverable_components with rationale.
   If no better agent exists, just re-route to same agent with stronger instruction.
3. Use ONLY names from all_known_agents — never invent agent names.

Output JSON: {{
  "updated_instructions": {{"agent_name": "instruction text", ...}},
  "uncoverable_components": ["ref1", "ref2"],
  "rationale": "..."
}}""",
            expected_output=(
                "JSON with updated_instructions dict, uncoverable_components list, rationale string."
            ),
            agent=agent,
        )

        crew = Crew(agents=[agent], tasks=[task], verbose=_CREW_VERBOSE)
        try:
            result   = crew_kickoff_with_retry(crew)
            res_dict = json.loads(result.raw) if not result.pydantic else result.pydantic.model_dump()
            updated = res_dict.get("updated_instructions", {})
            
            # Programmatically append naming/reference correction directives
            for agent_name in agents_to_rerun:
                agent_h = hallucinations_by_agent.get(agent_name, [])
                if agent_h:
                    correction_lines = ["\n\n[MANDATORY NAMING & REFERENCE CORRECTION]"]
                    for h in agent_h:
                        correction_lines.append(f"- You cited '{h['claimed_ref']}' which is not in the board database. {h['verdict']}")
                    correction_lines.append("You MUST use the exact, canonical names shown above to pass safety validation.")
                    
                    original_instruction = updated.get(agent_name, "")
                    if original_instruction:
                        updated[agent_name] = original_instruction + "\n" + "\n".join(correction_lines)
                    else:
                        updated[agent_name] = "\n".join(correction_lines)
            
            return (
                updated,
                res_dict.get("uncoverable_components", []),
            )
        except Exception as e:
            logger.error(f"_generate_instructions_llm failed: {e}")
            return {}, []

    def decide_rerun(self, validator_feedback: dict, memory: Optional[dict] = None) -> dict:
        memory = memory or {}

        # Step 1: Deterministic routing (no LLM)
        agents_to_rerun, reassignment_candidates = self._route_reruns_python(
            validator_feedback, memory
        )

        # Step 2: Narrow LLM call — instruction text + reassignment decisions only
        updated_instructions, uncoverable = self._generate_instructions_llm(
            agents_to_rerun, reassignment_candidates, validator_feedback, memory
        )

        # Hard filter: remove any hallucinated agent names
        manifest_path = os.path.join(self.run_dir, "agent_manifest.json")
        manifest_agents = set()
        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, 'r', encoding='utf-8') as f:
                    manifest = json.load(f)
                    manifest_agents = {a.get("agent_name") for a in manifest.get("dynamic_agents_to_spawn", []) if a.get("agent_name")}
            except Exception as e:
                logger.error(f"Failed to load manifest in decide_rerun: {e}")

        registry_agents = set(memory.get("agent_registry", {}).keys())
        all_known_set = set(memory.get("all_agent_results", {}).keys()) | manifest_agents | registry_agents
        rerun_set     = set(agents_to_rerun)
        invalid       = rerun_set - all_known_set
        if invalid:
            logger.warning(f"Strategic Engineer listed unknown agents (removing): {invalid}")
            rerun_set = rerun_set & all_known_set
            agents_to_rerun = list(rerun_set)

        # Update stable_agents: agents not in rerun set and not criticized by validator
        validator_feedbacks = validator_feedback.get("feedback", [])
        agents_criticized = {
            a for a in all_known_set
            if any(fb.startswith(a + ":") or fb.startswith(a + " ")
                   for fb in validator_feedbacks)
        }
        newly_stable = all_known_set - rerun_set - agents_criticized
        prev_stable  = set(memory.get("stable_agents", []))
        memory["stable_agents"] = list((prev_stable | newly_stable) - rerun_set)

        if uncoverable:
            logger.warning(f"Uncoverable components (no agent expertise): {uncoverable}")

        logger.info(f"Re-run plan: {agents_to_rerun}")

        return {
            "agents_to_rerun":        agents_to_rerun,
            "updated_instructions":   updated_instructions,
            "rationale":              f"Python routing: {len(agents_to_rerun)} agents selected",
            "uncoverable_components": uncoverable,
        }


# ── ValidatorContext dataclass ─────────────────────────────────────────────────

@dataclass
class ValidatorContext:
    """Minimal pre-sliced data for micro-validators. Built by ValidatorContextBuilder."""
    # Ground truth slices (pre-filtered to cited refs/nets only)
    all_refs:              Set[str]
    all_net_names:         Set[str]
    normalized_net_map:    Dict[str, str]           # {normalized_name: canonical_name}
    net_connectivity:      Dict[str, List[str]]     # {net_name: [component_refs]} — cited only
    component_nets:        Dict[str, List[str]]     # {ref: [net_names]} — cited only
    component_catalog:     Dict[str, Dict[str, str]] # {ref: {value, footprint, component_type}}
    power_net_names:       List[str]

    # Coverage
    agent_coverage:        Dict[str, Dict[str, Any]] # {agent_name: {status, covered_refs, ...}}
    covered_refs:          Set[str]
    uncoverable_refs:      Set[str]
    low_coverage_agents:   List[str]

    # Pre-extracted claims for HallucinationChecker
    cited_refs:                List[tuple]           # [(agent_name, ref), ...]
    cited_connectivity_claims: List[Dict[str, str]]  # [{agent, ref, claim_text}, ...]

    # For CertificationAgent
    conflict_report:           Dict[str, Any]
    iteration:                 int
    all_real_agents:           List[str]
    prior_feedback_history:    List[Dict[str, Any]]
    accumulated_must_cover:    List[str]
    uncoverable:               List[str]

    # Board complexity
    ic_count:              int
    type_inference_rate:   float

    # Unfiltered ground truth slices (optional for backward-compatibility in tests)
    raw_net_connectivity:  Optional[Dict[str, List[str]]] = None   # {net_name: [component_refs]} — unfiltered
    raw_component_nets:    Optional[Dict[str, List[str]]] = None   # {ref: [net_names]} — unfiltered


# ── ValidatorContextBuilder ────────────────────────────────────────────────────

class ValidatorContextBuilder:
    """
    Pure Python. No LLM. Builds minimal data slices for micro-validators.
    Called once per iteration before ValidatorPipeline runs.
    Standalone class — independently testable, no dependency on StrategicEngineer.
    """

    def __init__(self, run_dir: str):
        self.ground_truth_file = os.path.join(run_dir, "parsed_board.json")

    def _load_board(self) -> dict:
        with open(self.ground_truth_file, 'r', encoding='utf-8') as f:
            return json.load(f)

    @staticmethod
    def _normalize_net_name(net_name: str) -> str:
        """Strip leading /, lowercase, collapse _, -, spaces for alias matching."""
        return re.sub(r'[/_\-\s]', '', net_name.lstrip('/').lower())

    def _build_normalized_net_map(self, board: dict) -> dict:
        """Returns {normalized_name: canonical_name}."""
        result = {}
        for net in board.get("nets", []):
            name = net.get("name", "")
            if name:
                result[self._normalize_net_name(name)] = name
        return result

    def _extract_all_refs(self, board: dict) -> Set[str]:
        return {c.get("reference", "") for c in board.get("components", []) if c.get("reference")}

    def _extract_all_nets(self, board: dict) -> Set[str]:
        return {n.get("name", "") for n in board.get("nets", []) if n.get("name")}

    def _build_full_connectivity(self, board: dict) -> tuple:
        """Returns (net_connectivity, component_nets) for entire board."""
        net_to_comps: dict = {}
        comp_to_nets: dict = {}
        for c in board.get("components", []):
            ref           = c.get("reference", "")
            nets_for_comp = []
            for p in c.get("pads", []):
                net_name = p.get("net_name", "")
                if net_name:
                    net_to_comps.setdefault(net_name, []).append(ref)
                    nets_for_comp.append(net_name)
            if ref:
                comp_to_nets[ref] = sorted(set(nets_for_comp))
        return net_to_comps, comp_to_nets

    def _extract_cited_refs(self, strategic_report: dict, memory: dict) -> list:
        """Extract (agent_name, ref) pairs from structured fields only — not free text."""
        cited = []
        for agent_name, result in memory.get("all_agent_results", {}).items():
            for iss in result.get("issues", []):
                targets = iss.get("targets", [])
                if isinstance(targets, list):
                    for t in targets:
                        ref = t.get("ref", "")
                        if ref:
                            cited.append((agent_name, t))
            for rec in result.get("recommendations", []):
                targets = rec.get("targets", [])
                if isinstance(targets, list):
                    for t in targets:
                        ref = t.get("ref", "")
                        if ref:
                            cited.append((agent_name, t))
        return cited

    def _extract_connectivity_claims(self, strategic_report: dict, memory: dict) -> list:
        """
        Extract connectivity claims without fragile keywords.
        Identifies any issue or recommendation text that makes an association or connection claim
        by referencing multiple nets/components.
        """
        board = self._load_board()
        all_refs = self._extract_all_refs(board)
        all_net_names = self._extract_all_nets(board)
        normalized_net_map = self._build_normalized_net_map(board)

        claims = []
        for agent_name, result in memory.get("all_agent_results", {}).items():
            raw_claims = []
            for iss in result.get("issues", []):
                text = iss.get("issue", "")
                targets = iss.get("targets", [])
                if text and isinstance(targets, list):
                    for t in targets:
                        ref = t.get("ref", "")
                        if ref:
                            raw_claims.append((text, t))
            for rec in result.get("recommendations", []):
                text = rec.get("recommendation", "")
                targets = rec.get("targets", [])
                if text and isinstance(targets, list):
                    for t in targets:
                        ref = t.get("ref", "")
                        if ref:
                            raw_claims.append((text, t))

            for text, target_dict in raw_claims:
                ref = target_dict.get("ref", "")
                # 1. Extract component references mentioned in claim text
                mentioned_refs = []
                for r in all_refs:
                    if re.search(r'\b' + re.escape(r) + r'\b', text):
                        mentioned_refs.append(r)

                # 2. Extract net names mentioned in claim text
                mentioned_nets = []
                for n in all_net_names:
                    if re.search(r'\b' + re.escape(n) + r'\b', text):
                        mentioned_nets.append(n)
                    elif self._normalize_net_name(n) in self._normalize_net_name(text):
                        mentioned_nets.append(n)

                mentioned_refs = sorted(set(mentioned_refs))
                mentioned_nets = sorted(set(mentioned_nets))

                # Check if the primary target ref itself contains component refs or net names
                primary_refs = []
                primary_nets = []
                parts = [p.strip() for p in re.split(r'(?i)\s+and\s+|\s+or\s+|\s*,\s*|\s*\&\s*|\s*\+\s*', ref) if p.strip()]
                for p in parts:
                    if p in all_refs:
                        primary_refs.append(p)
                    elif p in all_net_names or self._normalize_net_name(p) in normalized_net_map:
                        primary_nets.append(p)

                # Combine all unique mentions
                total_refs = sorted(set(mentioned_refs + primary_refs))
                total_nets = sorted(set(mentioned_nets + primary_nets))

                # A claim is a connectivity claim if it mentions:
                # - At least two distinct components, OR
                # - At least one component and one net name, OR
                # - At least two net names.
                is_connectivity_claim = (
                    len(total_refs) >= 2
                    or (len(total_refs) >= 1 and len(total_nets) >= 1)
                    or len(total_nets) >= 2
                )

                if is_connectivity_claim:
                    claims.append({
                        "agent":      agent_name,
                        "target":     target_dict,
                        "ref":        ref,
                        "claim_text": text,
                    })
        return claims

    def _build_agent_coverage(self, memory: dict) -> dict:
        coverage = {}
        for agent_name, result in memory.get("all_agent_results", {}).items():
            per_ref_verdicts = result.get("per_ref_verdicts", [])
            covered_refs = []
            if per_ref_verdicts:
                covered_refs = [v.get("ref") for v in per_ref_verdicts if v.get("ref")]
            if not covered_refs:
                # Fallback: extract from issues + recs
                covered_refs = list({
                    t.get("ref")
                    for iss in result.get("issues", [])
                    for t in iss.get("targets", []) if t.get("ref")
                } | {
                    t.get("ref")
                    for rec in result.get("recommendations", [])
                    for t in rec.get("targets", []) if t.get("ref")
                })
            coverage[agent_name] = {
                "status":             result.get("status", "?"),
                "covered_refs":       sorted(set(covered_refs)),
                "coverage_warning":   result.get("coverage_warning"),
            }
        return coverage

    def _build_covered_refs(self, memory: dict) -> Set[str]:
        covered: Set[str] = set()
        failed_agents = set(memory.get("failed_agents", {}).keys())
        
        for agent_name, result in memory.get("all_agent_results", {}).items():
            # Exclude any agents whose latest run failed in this iteration
            if agent_name in failed_agents:
                continue
                
            per_ref_verdicts = result.get("per_ref_verdicts", [])
            if not per_ref_verdicts:
                # Fallback to issues and recommendations
                fallback = set()
                for iss in result.get("issues", []):
                    targets = iss.get("targets", [])
                    if isinstance(targets, list):
                        for t in targets:
                            r = t.get("ref", "")
                            if r: fallback.add(r)
                for rec in result.get("recommendations", []):
                    targets = rec.get("targets", [])
                    if isinstance(targets, list):
                        for t in targets:
                            r = t.get("ref", "")
                            if r: fallback.add(r)
                analyzed = list(fallback)
            else:
                analyzed = [v.get("ref") for v in per_ref_verdicts if v.get("ref")]

            # Trust-but-Verify (Text-Citation check)
            status = result.get("status", "no_issue")
            cited_refs = set()
            for iss in result.get("issues", []):
                targets = iss.get("targets", [])
                if isinstance(targets, list):
                    for t in targets:
                        r = t.get("ref", "")
                        if r: cited_refs.add(r)
            for rec in result.get("recommendations", []):
                targets = rec.get("targets", [])
                if isinstance(targets, list):
                    for t in targets:
                        r = t.get("ref", "")
                        if r: cited_refs.add(r)

            for r in analyzed:
                if not r:
                    continue
                # If it's a focused agent, verify text citation or clean status
                if agent_name.startswith("focused_"):
                    ref_clean = r.lower().replace("-", "_").replace("(", "").replace(")", "").replace("/", "_")
                    if ref_clean in agent_name:
                        if status in ("no_issue", "clean", "approved") or r in cited_refs:
                            covered.add(r)
                else:
                    # For global specialists, any reference analyzed by the agent is covered
                    if r in analyzed:
                        covered.add(r)
        return covered

    def _find_low_coverage_agents(self, memory: dict) -> list:
        return [
            name for name, result in memory.get("all_agent_results", {}).items()
            if result.get("coverage_warning") == "LOW_COVERAGE_CLEAN"
        ]

    def _extract_component_catalog(self, board: dict) -> dict:
        """Returns {ref: {value, footprint, component_type}} for all components."""
        return {
            c.get("reference", ""): {
                "value":          c.get("value", ""),
                "footprint":      c.get("footprint", ""),
                "component_type": c.get("component_type", "unknown"),
            }
            for c in board.get("components", [])
            if c.get("reference")
        }

    def _get_all_real_agents(self, memory: dict) -> list:
        return sorted(
            set(memory.get("all_agent_results", {}).keys())
            | set(memory.get("failed_agents", {}).keys())
        )

    def _get_prior_feedback(self, memory: dict) -> list:
        history = memory.get("validator_feedback_history", [])
        return history[-2:]   # last 2 iterations only

    def _get_accumulated_must_cover(self, memory: dict) -> list:
        history = memory.get("validator_feedback_history", [])
        raw_accumulated = {ref for fb in history[-2:] for ref in fb.get("must_cover", [])}
        covered = self._build_covered_refs(memory)
        uncoverable = set(memory.get("uncoverable_components", []))
        return sorted(raw_accumulated - covered - uncoverable)

    def _count_ics(self, board: dict) -> int:
        _IC_TYPES = {"ic", "microcontroller", "regulator", "rf_ic", "crystal_oscillator",
                     "sensor", "power_ic", "driver", "oscillator"}
        return sum(
            1 for c in board.get("components", [])
            if c.get("component_type", "unknown") in _IC_TYPES
        )

    def build(self, strategic_report: dict, memory: dict) -> ValidatorContext:
        """Build ValidatorContext — pure Python, no LLM."""
        board              = self._load_board()
        all_refs           = self._extract_all_refs(board)
        all_net_names      = self._extract_all_nets(board)
        full_net_conn, full_comp_nets = self._build_full_connectivity(board)

        # Pre-extract cited refs to filter connectivity maps
        cited_refs         = self._extract_cited_refs(strategic_report, memory)
        cited_ref_set      = {t.get("ref") for _, t in cited_refs if t.get("ref")}
        cited_net_set: Set[str] = set()
        for ref in cited_ref_set:
            for net in full_comp_nets.get(ref, []):
                cited_net_set.add(net)

        # Pre-filter: only cited nets/refs to keep validator context small
        filtered_net_conn  = {net: comps for net, comps in full_net_conn.items()
                              if net in cited_net_set}
        filtered_comp_nets = {ref: nets for ref, nets in full_comp_nets.items()
                              if ref in cited_ref_set}

        return ValidatorContext(
            all_refs                  = all_refs,
            all_net_names             = all_net_names,
            normalized_net_map        = self._build_normalized_net_map(board),
            net_connectivity          = filtered_net_conn,
            component_nets            = filtered_comp_nets,
            raw_net_connectivity      = full_net_conn,
            raw_component_nets        = full_comp_nets,
            component_catalog         = self._extract_component_catalog(board),
            power_net_names           = board.get("parser_metadata", {}).get("power_net_names", []),

            agent_coverage            = self._build_agent_coverage(memory),
            covered_refs              = self._build_covered_refs(memory),
            uncoverable_refs          = set(memory.get("uncoverable_components", [])),
            low_coverage_agents       = self._find_low_coverage_agents(memory),

            cited_refs                = cited_refs,
            cited_connectivity_claims = self._extract_connectivity_claims(strategic_report, memory),

            conflict_report           = strategic_report.get("conflict_report", {}),
            iteration                 = memory.get("iteration", 0),
            all_real_agents           = self._get_all_real_agents(memory),
            prior_feedback_history    = self._get_prior_feedback(memory),
            accumulated_must_cover    = self._get_accumulated_must_cover(memory),
            uncoverable               = list(memory.get("uncoverable_components", [])),

            ic_count                  = self._count_ics(board),
            type_inference_rate       = board.get("parser_metadata", {}).get("type_inference_rate", 1.0),
        )
