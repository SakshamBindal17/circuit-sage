"""
Command-Line Interface and Flow Orchestration entry point for the KiCAD Multi-Agent PCB Validation System.
Sets up environment variables, logging parameters, RunTracer, and drives the iterative loop flow.
"""
import os
import re
import sys
import uuid
import json
import shutil
import logging
import argparse
import hashlib
from typing import Dict, List, Any

# ── Load Config & Environment variables first ─────────────────────────────────
from kicad_agent import config
from kicad_agent.utils.logging import (
    setup_logging, add_file_handler, phase_banner, iteration_banner,
    install_stdout_filter,
)

# Install stdout filter to clean up CrewAI RICH logs if verbosity is off
install_stdout_filter()

from pydantic import BaseModel, Field
from crewai.flow.flow import Flow, start

# Clean nested imports from our local package packages
from kicad_agent.core.schemas import PCBAnalysisState
from kicad_agent.core.memory import MemoryLayer
from kicad_agent.core.tracer import RunTracer, BudgetExhaustedError
from kicad_agent.agents.parser import ParserAgent
from kicad_agent.agents.planner import PlannerAgent
from kicad_agent.agents.dynamic_engine import DynamicAgentEngine
from kicad_agent.agents.strategic_engineer import StrategicEngineer, ValidatorContextBuilder
from kicad_agent.agents.validators.pipeline import ValidatorPipeline
from kicad_agent.reporting.generator import ReportGeneratorAgent
from kicad_agent.utils.file_io import atomic_write_json

logger = logging.getLogger("Main")


def get_file_sha256(path: str) -> str:
    """Computes the SHA-256 hash of a file."""
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            sha256.update(chunk)
    return sha256.hexdigest()


def _save_iteration_snapshot(run_dir: str, iteration: int, strategic_report: dict, validator_result: dict, memory: dict = None):
    """Saves top-level latest copies AND per-iteration subdirectory."""
    # Top-level: overwritten — always reflects latest state
    atomic_write_json(os.path.join(run_dir, "strategic_report.json"),     strategic_report)
    atomic_write_json(os.path.join(run_dir, "safety_certification.json"), validator_result)

    # Per-iteration: never overwritten — full history for debugging
    iter_dir = os.path.join(run_dir, f"iter_{iteration}")
    os.makedirs(iter_dir, exist_ok=True)
    atomic_write_json(os.path.join(iter_dir, "strategic_report.json"),     strategic_report)
    atomic_write_json(os.path.join(iter_dir, "safety_certification.json"), validator_result)
    
    if memory:
        atomic_write_json(os.path.join(run_dir, "iteration_state.json"), memory)
        atomic_write_json(os.path.join(iter_dir, "iteration_state.json"), memory)

    # Snapshot agent reports for this iteration
    agent_reports_src = os.path.join(run_dir, "agent_reports")
    agent_reports_dst = os.path.join(iter_dir, "agent_reports")
    if os.path.exists(agent_reports_src):
        if os.path.exists(agent_reports_dst):
            logger.warning(f"iter_{iteration} snapshot: agent_reports already snapshotted — skipping duplicate")
        else:
            shutil.copytree(agent_reports_src, agent_reports_dst)
    else:
        logger.warning(f"iter_{iteration} snapshot: no agent_reports directory at {agent_reports_src} — snapshot incomplete")

    logger.debug(f"Iteration {iteration} snapshots saved.")


def _validate_manifest_refs(manifest_data: dict, parsed_data: dict) -> dict:
    """Remove context_requests referencing components/nets that don't exist in parsed_data.

    This catches LLM planner hallucinations (e.g. P7 in Ruuvi) early instead of
    letting them crash agents every iteration.
    """
    valid_refs = {c.get("reference", "") for c in parsed_data.get("components", [])}
    valid_nets = {str(n.get("name", "")) for n in parsed_data.get("nets", [])}
    valid_nets |= {str(n.get("code", "")) for n in parsed_data.get("nets", [])}

    for agent in manifest_data.get("dynamic_agents_to_spawn", []):
        cleaned = []
        for req in agent.get("context_requests", []):
            kind = req.get("kind")
            ref = req.get("ref", "")
            if kind == "component" and ref not in valid_refs:
                logger.warning(
                    f"Manifest validation: removing invalid component ref '{ref}' "
                    f"from agent '{agent.get('agent_name', '?')}' (does not exist in parsed board)"
                )
                continue
            if kind == "net" and ref not in valid_nets:
                logger.warning(
                    f"Manifest validation: removing invalid net ref '{ref}' "
                    f"from agent '{agent.get('agent_name', '?')}' (does not exist in parsed board)"
                )
                continue
            cleaned.append(req)
        agent["context_requests"] = cleaned
    return manifest_data

class PCBAnalysisFlow(Flow[PCBAnalysisState]):
    def __init__(self, run_dir: str, parsed_data: dict, manifest_path: str, tracer=None):
        super().__init__()
        self.run_dir       = run_dir
        self.parsed_data   = parsed_data
        self.manifest_path = manifest_path
        self.tracer        = tracer

        self.engine          = DynamicAgentEngine(run_dir, parsed_data, manifest_path, config.MODEL, debug_mode=config.DEBUG_MODE, tracer=tracer)
        self.orchestrator    = StrategicEngineer(run_dir, config.MODEL, debug_mode=config.DEBUG_MODE)
        self.context_builder = ValidatorContextBuilder(run_dir)
        self.qa_officer      = ValidatorPipeline(
            run_dir,
            config.MODEL,
            context_builder = self.context_builder,
            debug_mode      = config.DEBUG_MODE,
            tracer          = tracer,
        )
        self.planner = PlannerAgent(parsed_data=parsed_data, model_name=config.MODEL, debug_mode=config.DEBUG_MODE)

    @start()
    def intelligence_loop(self):
        phase_banner("INTELLIGENCE LOOP", f"max_iterations={config.MAX_ITERATIONS} | framework=CrewAI")

        validation_status    = "needs_revision"
        agents_to_rerun      = None
        updated_instructions = None
        validator_feedback   = None

        memory = self.state.model_dump()
        
        # Load from checkpoint if resuming
        if memory.get("iteration", 0) > 0:
            validator_feedback = memory["validator_feedback_history"][-1] if memory.get("validator_feedback_history") else None
            validation_status = validator_feedback.get("status", "needs_revision") if validator_feedback else "needs_revision"
            logger.info(f"Resuming analysis loop from Iteration {memory['iteration'] + 1}/{config.MAX_ITERATIONS}")

        memory_layer = MemoryLayer.from_dict(memory.get("memory_layer_data", {}))

        while validation_status not in ("approved", "approved_no_findings") and memory["iteration"] < config.MAX_ITERATIONS:
            iter_num = memory["iteration"] + 1
            iteration_banner(iter_num, config.MAX_ITERATIONS)

            # ── Token budget guard ────────────────────────────────────────────
            try:
                self.tracer.check_budget()
            except BudgetExhaustedError as e:
                logger.warning(f"Token budget exceeded — stopping analysis loop: {e}")
                break

            forced_agents = []
            if memory["iteration"] > 0 and validator_feedback:
                failed = list(memory.get("failed_agents", {}).keys())
                if failed:
                    logger.warning(f"Re-queuing failed agents from previous iteration: {failed}")
                    memory["failed_agents"] = {}

                logger.info("Strategic Engineer computing re-run plan...")
                rerun_plan           = self.orchestrator.decide_rerun(validator_feedback, memory)
                agents_to_rerun      = rerun_plan.get("agents_to_rerun") or []
                updated_instructions = rerun_plan.get("updated_instructions") or {}

                if failed:
                    merged = list(set(agents_to_rerun) | set(failed))
                    agents_to_rerun = merged

                uncoverable = rerun_plan.get("uncoverable_components", [])
                if uncoverable:
                    logger.warning(f"Uncoverable components (no agent expertise): {uncoverable}")
                    prev_uncoverable = set(memory.get("uncoverable_components", []))
                    memory["uncoverable_components"] = list(prev_uncoverable | set(uncoverable))

                # Stuck must_cover detection (Layer 1)
                curr_must_cover = set(validator_feedback.get("must_cover", []))
                history = memory.get("validator_feedback_history", [])
                if curr_must_cover and len(history) >= 2:
                    prev_must_cover = set(history[-2].get("must_cover", []))
                    stuck = sorted(curr_must_cover & prev_must_cover)
                    if stuck:
                        logger.warning(f"Stuck must_cover components: {stuck} — spawning dedicated focused agents")
                        existing_agent_names = (
                            set(memory.get("all_agent_results", {}).keys())
                            | set(memory.get("failed_agents", {}).keys())
                            | set(memory.get("agent_registry", {}).keys())
                        )
                        for ref in stuck:
                            safe_ref   = ref.lower().replace("-", "_").replace("(", "").replace(")", "").replace("/", "_")
                            agent_name = f"focused_{safe_ref}_agent"
                            if agent_name in existing_agent_names:
                                if agent_name not in agents_to_rerun:
                                    agents_to_rerun.append(agent_name)
                            else:
                                forced_agents.append({
                                    "agent_name": agent_name,
                                    "role":       "PCB Component Specialist",
                                    "goal": (
                                        f"Perform a complete, dedicated analysis of component {ref}: "
                                        f"its value, all pad-to-net connections, role in the circuit, "
                                        f"and any electrical or reliability risks."
                                    ),
                                    "context_requests": [
                                        {"kind": "component", "ref": ref},
                                        {"kind": "domain", "ref": "nets"},
                                        {"kind": "domain", "ref": "components"},
                                    ],
                                    "engineering_justification": f"{ref} remains uncovered after multiple attempts.",
                                })
                                logger.info(f"  Focused agent spawned: {agent_name} → covers {ref}")

                # Inject re-planned agents
                for _rpa in memory.pop("replan_pending_agents", []):
                    _rpa_name = _rpa.get("agent_name") if isinstance(_rpa, dict) else None
                    if _rpa_name and _rpa_name not in {a.get("agent_name") for a in forced_agents}:
                        forced_agents.append(_rpa)

                if not agents_to_rerun and not forced_agents:
                    logger.warning("No agents selected for re-run despite rejection — stopping early.")
                    break

            # Run parallel specialist engines
            logger.info(f"Running sub-agents in parallel batches...")
            self.engine.run(
                agents_to_rerun=agents_to_rerun,
                updated_instructions=updated_instructions,
                memory=memory,
                iteration=iter_num,
                memory_layer=memory_layer,
                forced_agents=forced_agents,
            )

            # Strategic Engineer aggregation
            if forced_agents:
                memory["forced_agents_last_iter"] = [fa["agent_name"] for fa in forced_agents]
            else:
                memory.pop("forced_agents_last_iter", None)

            logger.info("Strategic Engineer: aggregating + detecting conflicts...")
            strategic_report = self.orchestrator.aggregate_and_detect_conflicts(memory)

            memory["conflicts_history"].append(strategic_report.get("conflict_report", {}))
            memory["known_critical_issues"] = (
                strategic_report.get("aggregated_summary", {}).get("critical_issues", [])
            )

            # QA Validator Fact-checking
            logger.info("QA Validator: auditing against ground truth...")
            validator_feedback = self.qa_officer.run(strategic_report, memory)
            validation_status  = validator_feedback.get("status", "needs_revision")

            if validation_status == "approved_no_findings":
                logger.info("Status: APPROVED_NO_FINDINGS — no issues identified, exiting loop.")

            # Planner post-iter-1 re-plan trigger
            if iter_num == 1 and not memory.get("replan_done") and validator_feedback.get("must_cover"):
                phase_banner("PLANNER RE-PLAN", "Post-iter-1 coverage gap analysis")
                try:
                    with open(self.manifest_path, 'r', encoding='utf-8') as _mf:
                        _current_manifest = json.load(_mf)
                    _replan = self.planner.replan_manifest(
                        current_manifest=_current_manifest,
                        strategic_report=strategic_report,
                        must_cover=validator_feedback.get("must_cover", []),
                        uncoverable=memory.get("uncoverable_components", []),
                    )
                    _new_agents = _replan.get("new_agents", [])
                    if _new_agents:
                        _current_manifest["dynamic_agents_to_spawn"].extend(_new_agents)
                        atomic_write_json(self.manifest_path, _current_manifest)
                        memory["replan_pending_agents"] = _new_agents
                        logger.info(f"Re-plan: {len(_new_agents)} new agent(s) spawned.")
                except Exception as _replan_err:
                    logger.error(f"Re-plan trigger failed: {_replan_err}")
                memory["replan_done"] = True

            memory["validator_feedback_history"].append(validator_feedback)

            # Must_cover_history tracking
            memory.setdefault("must_cover_history", []).append({
                "must_cover": validator_feedback.get("must_cover", []),
                "agents_attempted": {
                    ref: [
                        name for name, result in memory["all_agent_results"].items()
                        if ref in [
                            v.get("ref", "") for v in result.get("per_ref_verdicts", [])
                        ]
                    ]
                    for ref in validator_feedback.get("must_cover", [])
                }
            })

            memory["iteration"] += 1
            memory["memory_layer_data"] = memory_layer.to_dict()

            logger.info(f"Iteration {iter_num} → {validation_status.upper()}")

            # Sync state back to flow Pydantic state
            updated_state = PCBAnalysisState(**memory)
            for field in updated_state.model_fields:
                setattr(self.state, field, getattr(updated_state, field))

            _save_iteration_snapshot(self.run_dir, iter_num, strategic_report, validator_feedback, memory)

        phase_banner("LOOP COMPLETE", f"status={validation_status.upper()} | iterations={memory['iteration']}")
        return validation_status


def main():
    parser = argparse.ArgumentParser(
        description="Multi-Agent PCB Validation System — Deterministic S-expression parser + CrewAI parallel specialist agents."
    )
    parser.add_argument(
        "-p", "--pcb",
        help="Path to the .kicad_pcb board file to analyze.",
        default=None
    )
    parser.add_argument(
        "-i", "--iterations",
        type=int,
        help="Override the maximum analysis loop iterations.",
        default=config.MAX_ITERATIONS
    )
    parser.add_argument(
        "-r", "--resume",
        action="store_true",
        help="Resume analysis from a previous interrupted run's checkpoint."
    )
    parser.add_argument(
        "-d", "--debug",
        action="store_true",
        help="Enable full DEBUG level log outputs in terminal."
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Show raw CrewAI Rich agent-thinking logs in terminal."
    )
    parser.add_argument(
        "--no-slicing",
        action="store_true",
        help="Deactivate precision component context slicing (overrides .env)."
    )
    parser.add_argument(
        "--no-guards",
        action="store_true",
        help="Deactivate deterministic graph-traversal connectivity verification (overrides .env)."
    )

    args = parser.parse_args()

    # Load CLI overrides into config module
    config.MAX_ITERATIONS = args.iterations
    if args.debug:
        config.DEBUG_MODE = True
        setup_logging(level=logging.DEBUG)
    else:
        setup_logging(level=logging.DEBUG if config.DEBUG_MODE else logging.INFO)

    if args.verbose:
        os.environ["CREWAI_VERBOSE"] = "true"
        config.CREWAI_VERBOSE = True
    if args.no_slicing:
        os.environ["ENABLE_CONTEXT_SLICING"] = "false"
        config.ENABLE_CONTEXT_SLICING = False
    if args.no_guards:
        os.environ["ENABLE_GRAPH_TRAVERSAL_GUARDS"] = "false"
        config.ENABLE_GRAPH_TRAVERSAL_GUARDS = False

    phase_banner("MULTI-AGENT PCB VALIDATION SYSTEM", f"debug={'ON' if config.DEBUG_MODE else 'OFF'} | framework=CrewAI")
    logger.info(f"Model          : {config.MODEL}")
    logger.info(f"Max iterations : {config.MAX_ITERATIONS}")
    logger.info(f"Context Slicing: {str(config.ENABLE_CONTEXT_SLICING).upper()}")
    logger.info(f"Graph Guards   : {str(config.ENABLE_GRAPH_TRAVERSAL_GUARDS).upper()}")

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # Fallback to interactive prompt if no pcb path supplied
    if args.pcb:
        sample_file = os.path.abspath(args.pcb)
    else:
        raw = input("Path to .kicad_pcb file: ").strip().strip('"').strip("'")
        if not raw:
            logger.error("No KiCad file path provided.")
            return
        sample_file = os.path.abspath(raw)

    if not sample_file.endswith(".kicad_pcb"):
        logger.error("File must be a .kicad_pcb file")
        return
    if not os.path.exists(sample_file):
        logger.error(f"PCB file not found: {sample_file}")
        return

    pcb_filename = os.path.basename(sample_file)
    board_name = re.sub(r"[^\w\-]", "_", pcb_filename.replace(".kicad_pcb", ""))

    board_runs_dir = os.path.join(base_dir, "runs", board_name)
    latest_file    = os.path.join(board_runs_dir, "latest_run_id.txt")

    resuming = False
    run_id = None
    run_dir = None
    checkpoint_data = None
    parsed_data = None

    checkpoint_found = False
    last_run_id = None
    last_run_dir = None
    parsed_output_file = None
    manifest_file = None

    if os.path.exists(latest_file):
        with open(latest_file, 'r', encoding='utf-8') as f:
            last_run_id = f.read().strip()
        last_run_dir = os.path.join(board_runs_dir, last_run_id)
        checkpoint_path = os.path.join(last_run_dir, "iteration_state.json")
        parsed_output_file = os.path.join(last_run_dir, "parsed_board.json")
        manifest_file = os.path.join(last_run_dir, "agent_manifest.json")

        if os.path.exists(checkpoint_path) and os.path.exists(parsed_output_file) and os.path.exists(manifest_file):
            try:
                with open(checkpoint_path, 'r', encoding='utf-8') as f:
                    checkpoint_data = json.load(f)

                # Verify board hash
                current_hash = get_file_sha256(sample_file)
                checkpoint_hash = checkpoint_data.get("board_hash")

                if checkpoint_hash == current_hash:
                    checkpoint_found = True
                else:
                    if args.resume:
                        logger.warning(
                            f"Checkpoint board hash mismatch!\n"
                            f"Current: {current_hash}\n"
                            f"Checkpoint: {checkpoint_hash}\n"
                            f"Starting a fresh run."
                        )
            except Exception as e:
                logger.warning(f"Failed to load checkpoint or parsed data: {e}.")

    if checkpoint_found:
        if args.resume:
            resuming = True
        else:
            # Prompt user with details of the incomplete run
            iter_done = checkpoint_data.get("iteration", 0)
            feedback_history = checkpoint_data.get("validator_feedback_history", [])
            
            print("\n" + "=" * 60)
            print(f"FOUND INCOMPLETE ANALYSIS FOR THIS PCB")
            print(f"Run ID: {last_run_id}")
            print(f"Iterations Completed: {iter_done}")
            
            if feedback_history:
                last_feedback = feedback_history[-1]
                accepted = len(last_feedback.get("finding_ledger", {}).get("accepted", []))
                rejected = len(last_feedback.get("finding_ledger", {}).get("rejected", []))
                status = last_feedback.get("status", "needs_revision")
                print(f"Last Iteration Status: {status.upper()}")
                print(f"Accepted Findings: {accepted}")
                print(f"Rejected/Quarantined: {rejected}")
            
            print("=" * 60)
            try:
                choice = input("Would you like to resume this previous run? (y/n): ").strip().lower()
                if choice in ("y", "yes"):
                    resuming = True
                else:
                    logger.info("User chose to start a fresh run.")
            except (KeyboardInterrupt, EOFError):
                logger.info("Interactive input interrupted or unavailable. Starting a fresh run.")
                resuming = False

        if resuming:
            try:
                with open(parsed_output_file, 'r', encoding='utf-8') as f:
                    parsed_data = json.load(f)
                run_id = last_run_id
                run_dir = last_run_dir
                logger.info(f"Resuming run ID: {run_id}")
            except Exception as e:
                logger.warning(f"Failed to load parsed board: {e}. Starting a fresh run.")
                resuming = False

    if not resuming:
        run_id = str(uuid.uuid4()).replace('-', '')[:12]
        run_dir = os.path.join(board_runs_dir, run_id)
        os.makedirs(run_dir, exist_ok=True)
        # Persist pointer to latest run
        with open(latest_file, 'w', encoding='utf-8') as f:
            f.write(run_id)

    add_file_handler(run_dir)
    logger.info(f"Run ID         : {run_id}")
    logger.info(f"Run workspace  : {run_dir}")

    manifest_file = os.path.join(run_dir, "agent_manifest.json")

    if resuming:
        logger.info("Skipping Parse and Plan phases (restored from checkpoint).")
    else:
        # ── PHASE 1: PARSE ────────────────────────────────────────────────────────
        phase_banner("PHASE 1 — PARSE", "Deterministic · No LLM")
        parser = ParserAgent(sample_file)
        parser.parse()
        parsed_data = parser.parsed_data

        parsed_output_file = os.path.join(run_dir, "parsed_board.json")
        atomic_write_json(parsed_output_file, parsed_data)

        # Deterministic Pre-Scan Check
        from kicad_agent.core.prescan import DeterministicPreScan
        prescanner = DeterministicPreScan(parsed_data)
        deterministic_findings = prescanner.run_checks()
        det_file = os.path.join(run_dir, "deterministic_findings.json")
        atomic_write_json(det_file, deterministic_findings)
        logger.info(f"Deterministic Pre-Scan Complete → open_nets={len(deterministic_findings['single_pin_nets'])} | decoupling_gaps={len(deterministic_findings['decoupling_issues'])}")

        parser_meta = parsed_data.get("parser_metadata", {})
        confidence  = parser_meta.get("confidence", "high")
        if confidence == "low":
            logger.warning(f"PARSER CONFIDENCE: LOW. Failed checks: {parser_meta.get('failed_checks')}")
        elif confidence == "medium":
            logger.warning(f"PARSER CONFIDENCE: MEDIUM. Failed checks: {parser_meta.get('failed_checks')}")

        n_comp = len(parsed_data["components"])
        n_nets = len(parsed_data["nets"])
        logger.info(f"Parsed → {n_comp} components | {n_nets} nets")

        # ── PHASE 2: PLAN ─────────────────────────────────────────────────────────
        phase_banner("PHASE 2 — PLAN", f"model={config.MODEL} | framework=CrewAI")
        planner       = PlannerAgent(parsed_data=parsed_data, model_name=config.MODEL, debug_mode=config.DEBUG_MODE)
        manifest_json = planner.generate_manifest()

        manifest_data_raw = json.loads(manifest_json)
        manifest_data_raw = _validate_manifest_refs(manifest_data_raw, parsed_data)
        atomic_write_json(manifest_file, manifest_data_raw)

        spawned_agents = manifest_data_raw.get("dynamic_agents_to_spawn", [])
        logger.info(f"Agents planned : {len(spawned_agents)}")
        for a in spawned_agents:
            logger.info(f"  → {a['agent_name']}")

    # ── ITERATIVE INTELLIGENCE LOOP ───────────────────────────────────────────
    tracer = RunTracer(run_dir)
    try:
        flow = PCBAnalysisFlow(run_dir=run_dir, parsed_data=parsed_data, manifest_path=manifest_file, tracer=tracer)
        if resuming and checkpoint_data:
            state_data = PCBAnalysisState(**checkpoint_data)
            for field in state_data.model_fields:
                setattr(flow.state, field, getattr(state_data, field))
            logger.info(f"Initialized flow state from checkpoint (Iteration {flow.state.iteration})")
        else:
            flow.state.board_hash = get_file_sha256(sample_file)

        final_status = flow.kickoff()
    finally:
        tracer.close()
        tracer.write_summary({
            "board_name":      board_name,
            "run_id":          run_id,
            "iterations_done": getattr(flow, "state", None) and flow.state.iteration or 0,
            "final_status":    final_status if "final_status" in locals() else "unknown",
        })

    if not final_status or not isinstance(final_status, str):
        history      = flow.state.validator_feedback_history
        final_status = history[-1].get("status", "needs_revision") if history else "needs_revision"

    logger.info(f"All outputs saved to: {run_dir}")

    # ── PHASE 3: REPORT GENERATION ────────────────────────────────────────────
    phase_banner("PHASE 3 — REPORT", f"model={config.MODEL} | framework=CrewAI")
    reporter    = ReportGeneratorAgent(run_dir=run_dir, model_name=config.MODEL, board_name=board_name)
    report_path = reporter.run(qa_status=final_status, iterations_done=flow.state.iteration, max_iterations=config.MAX_ITERATIONS)
    if report_path:
        logger.info(f"Report → {report_path}")


if __name__ == "__main__":
    main()
