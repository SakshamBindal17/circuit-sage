"""
ValidatorPipeline — Orchestrates the decomposed validation stages in parallel.
Applies final deterministic hard thresholds and records safety certifications.
"""
import os
import logging
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from crewai import LLM

from kicad_agent.core.schemas import CertificationInput
from kicad_agent.utils.file_io import atomic_write_json
from .hallucination import HallucinationChecker
from .completeness import CompletenessChecker
from .certification import CertificationAgent, normalize_conflicts

logger = logging.getLogger("ValidatorAgent")


class ValidatorPipeline:
    def __init__(
        self,
        run_dir:         str,
        model_name:      str,
        context_builder,
        debug_mode:      bool = True,
        tracer           = None,
    ):
        self.run_dir         = run_dir
        self.model_name      = model_name
        self.context_builder = context_builder
        self.debug_mode      = debug_mode
        self.tracer          = tracer

    def run(self, strategic_report: dict, memory: Optional[dict] = None) -> dict:
        memory = memory or {}

        # Step 1: Build minimal context (deterministic, no LLM)
        ctx = self.context_builder.build(strategic_report, memory)

        # Step 2: Run micro-validators in parallel (thread-safe LLM instances)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_halluc   = pool.submit(
                HallucinationChecker(
                    LLM(model=self.model_name, temperature=0.0)
                ).run, ctx
            )
            f_complete = pool.submit(
                CompletenessChecker(
                    LLM(model=self.model_name, temperature=0.0)
                ).run, ctx
            )
        halluc_result   = f_halluc.result()
        complete_result = f_complete.result()

        # Step 3: Merge hallucinations list in Python
        all_hallucinations = (
            [h.model_dump() for h in halluc_result.existence_hallucinations] +
            [h.model_dump() for h in halluc_result.connectivity_hallucinations]
        )

        # Step 4: Final Synthesis via CertificationAgent
        cert_inputs = CertificationInput(
            hallucinations         = all_hallucinations,
            completeness_result    = complete_result,
            conflict_report        = ctx.conflict_report,
            all_real_agents        = ctx.all_real_agents,
            prior_feedback_history = ctx.prior_feedback_history,
            accumulated_must_cover = ctx.accumulated_must_cover,
            iteration              = ctx.iteration,
        )
        res_dict = CertificationAgent(
            self.run_dir,
            LLM(model=self.model_name, temperature=0.0),
        ).certify(cert_inputs)

        # Step 5: Build the only findings that may be published, then enforce
        # deterministic fail-closed approval rules.
        res_dict["finding_ledger"] = self._build_finding_ledger(
            memory,
            all_hallucinations,
            normalize_conflicts(ctx.conflict_report),
        )
        uncoverable = ctx.uncoverable
        res_dict    = self._apply_hard_rules(
            res_dict,
            uncoverable,
            failed_agents=memory.get("failed_agents", {}),
        )

        # Step 6: approved_no_findings check
        has_any_findings = bool(
            res_dict.get("finding_ledger", {}).get("accepted", [])
        )
        if (res_dict.get("status") == "approved" and
                not res_dict.get("hallucinations") and
                not res_dict.get("must_cover") and
                not res_dict.get("conflicts") and
                not has_any_findings):
            res_dict["status"] = "approved_no_findings"

        # Step 7: Log + Persist
        self._log_validation_result(res_dict)
        atomic_write_json(
            os.path.join(self.run_dir, "safety_certification.json"),
            res_dict,
        )
        return res_dict

    @staticmethod
    def _finding_id(agent_name: str, target: str, issue: str) -> str:
        raw = json.dumps(
            [agent_name.strip(), target.strip(), issue.strip()],
            separators=(",", ":"),
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _build_finding_ledger(
        self, memory: dict, hallucinations: list, conflicts: list
    ) -> dict:
        """Build the publishable finding ledger from active specialist reports only."""
        hallucinating_agents = {
            h.get("agent_name", "")
            for h in hallucinations
            if isinstance(h, dict) and h.get("agent_name")
        }
        conflict_agents = {
            agent
            for conflict in conflicts
            if isinstance(conflict, dict)
            for agent in conflict.get("agents_involved", [])
        }
        conflicting_targets = {
            t.get("ref", "")
            for conflict in conflicts
            if isinstance(conflict, dict)
            for t in conflict.get("targets", [])
            if t.get("ref")
        }

        accepted = []
        rejected = []
        for agent_name, result in memory.get("all_agent_results", {}).items():
            if result.get("report_status", "active") != "active":
                continue
            recommendations_by_target = {}
            for rec in result.get("recommendations", []):
                if not isinstance(rec, dict):
                    continue
                targets = rec.get("targets", [])
                rec_text = str(rec.get("recommendation", "")).strip()
                # Handle old schema fallback just in case
                if not targets and rec.get("target_component_or_net"):
                    targets = [{"ref": rec.get("target_component_or_net")}]
                for t in targets:
                    target = str(t.get("ref", "")).strip()
                    if target:
                        recommendations_by_target.setdefault(target, []).append(rec_text)

            for issue in result.get("issues", []):
                if not isinstance(issue, dict):
                    continue
                targets = issue.get("targets", [])
                description = str(issue.get("issue", "")).strip()
                if not description:
                    continue
                
                # Handle old schema fallback just in case
                if not targets and issue.get("component_or_net"):
                    targets = [{"ref": issue.get("component_or_net")}]
                    
                for t in targets:
                    target = str(t.get("ref", "")).strip()
                    if not target:
                        continue
                    item = {
                        "finding_id": self._finding_id(agent_name, target, description),
                        "source_agent": agent_name,
                        "component_or_net": target,
                        "description": description,
                        "impact": str(issue.get("impact", "")).strip(),
                        "severity": result.get("severity", "none"),
                        "recommendations": recommendations_by_target.get(target, []),
                    }
                    reasons = []
                    if agent_name in hallucinating_agents:
                        reasons.append("source agent has validator-rejected claims")
                    if agent_name in conflict_agents and target in conflicting_targets:
                        reasons.append(f"source agent is involved in an unresolved conflict on target {target}")
                    if reasons:
                        item["rejection_reasons"] = reasons
                        rejected.append(item)
                    else:
                        accepted.append(item)

        return {"accepted": accepted, "rejected": rejected}

    def _apply_hard_rules(
        self, res_dict: dict, uncoverable: list, failed_agents: Optional[dict] = None
    ) -> dict:
        """Calculate approval deterministically.

        'approved' means: the analysis is COMPLETE and TRUSTWORTHY.
        A board CAN be approved WITH findings — findings are reported
        to the engineer for review, not approval blockers.

        Only conditions where another iteration can actually help are blockers:
        - hallucinations: re-running the agent may produce correct claims
        - must_cover: re-running/reassigning can cover the component
        - conflicts: re-running can resolve contradictions
        - failed_agents: re-running after backoff may succeed
        """
        failed_agents = failed_agents or {}
        res_dict["conflicts"] = normalize_conflicts(res_dict.get("conflicts", []))
        blockers = []

        # ── Analysis integrity blockers (another iteration CAN fix these) ──
        if res_dict.get("hallucinations"):
            blockers.append("hallucinations")
        if res_dict.get("must_cover"):
            blockers.append("must_cover")
        if res_dict.get("conflicts"):
            blockers.append("conflicts")
        if failed_agents:
            blockers.append("failed_agents")

        # ── Informational warnings (another iteration CANNOT fix these) ──
        # These are logged and included in the report, but do NOT block approval.
        if res_dict.get("missing_checks"):
            res_dict["missing_checks_warning"] = res_dict["missing_checks"]
            logger.info(f"Informational: {len(res_dict['missing_checks'])} missing check(s) noted for report.")
        if uncoverable:
            res_dict["uncoverable_components_warning"] = uncoverable
            logger.warning(f"Informational: uncoverable components for engineer review: {uncoverable}")
        if res_dict.get("certification_error"):
            res_dict["certification_error_warning"] = res_dict["certification_error"]
            logger.warning(f"Informational: certification LLM error (non-blocking): {res_dict['certification_error']}")
        blocking_findings = [
            f for f in res_dict.get("finding_ledger", {}).get("accepted", [])
            if f.get("severity") in ("high", "medium")
        ]
        if blocking_findings:
            res_dict["accepted_findings_for_review"] = blocking_findings
            logger.info(f"Informational: {len(blocking_findings)} accepted medium/high finding(s) for engineer review.")

        res_dict["approval_blockers"] = blockers
        res_dict["status"] = "needs_revision" if blockers else "approved"

        status    = res_dict.get("status", "?").upper()
        n_halluc  = len(res_dict.get("hallucinations", []))
        n_missing = len(res_dict.get("missing_checks", []))
        n_must    = len(res_dict.get("must_cover", []))
        n_issues  = len(res_dict.get("issues", []))
        logger.info(
            f"QA: {status} | hallucinations={n_halluc} | "
            f"missing={n_missing} | must_cover={n_must} | issues={n_issues} | "
            f"blockers={blockers}"
        )
        return res_dict


    def _log_validation_result(self, result: dict) -> None:
        status = result.get("status", "?").upper()
        logger.debug(f"[QA] ── VALIDATION RESULT: {status} {'─'*30}")

        hallucinations = result.get("hallucinations", [])
        if hallucinations:
            logger.debug(f"[QA]   HALLUCINATIONS ({len(hallucinations)}):")
            for h in hallucinations:
                if isinstance(h, dict):
                    logger.debug(
                        f"[QA]     ✗ [{h.get('claimed_ref', h.get('ref', '?'))}] "
                        f"cited by {h.get('agent_name', '?')} — {h.get('verdict', '')}"
                    )
        else:
            logger.debug("[QA]   Hallucinations: none ✓")

        must_cover = result.get("must_cover", [])
        if must_cover:
            logger.debug(f"[QA]   MUST COVER (mandatory next iter): {must_cover}")
        else:
            logger.debug("[QA]   Must-cover: none ✓")

        missing = result.get("missing_checks", [])
        if missing:
            logger.debug(f"[QA]   MISSING ANALYSES ({len(missing)}):")
            for m in missing:
                logger.debug(f"[QA]     • {m}")
        else:
            logger.debug("[QA]   Missing analyses: none ✓")

        issues = result.get("issues", [])
        if issues:
            logger.debug(f"[QA]   ISSUES ({len(issues)}):")
            for iss in issues:
                logger.debug(f"[QA]     • {iss}")

        feedbacks = result.get("feedback", [])
        if feedbacks:
            logger.debug(f"[QA]   FEEDBACK FOR NEXT ITERATION ({len(feedbacks)}):")
            for fb in feedbacks:
                logger.debug(f"[QA]     → {fb}")

        logger.debug("[QA] " + "─" * 55)


# Backward-compatibility alias
ValidatorAgent = ValidatorPipeline
