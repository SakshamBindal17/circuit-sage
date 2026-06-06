"""
CertificationAgent — Chief QA Officer synthesis executor.
Evaluates structured validator outputs and issues final safety certifications.
"""
import json
import logging
from crewai import Agent, Task, Crew, LLM

from kicad_agent.config import CERT_TOKEN_WARN, CERT_TOKEN_HARD_ASSERT
from kicad_agent.core.schemas import CertificationInput

logger = logging.getLogger("CertificationAgent")


def normalize_conflicts(conflict_report) -> list:
    """Return the canonical list of active conflicts from any supported shape."""
    if isinstance(conflict_report, dict):
        conflicts = conflict_report.get("conflicts", [])
    elif isinstance(conflict_report, list):
        conflicts = conflict_report
    else:
        conflicts = []
    return conflicts if isinstance(conflicts, list) else []


class CertificationAgent:
    def __init__(self, run_dir: str, llm):
        self.run_dir = run_dir
        self.llm     = llm

    def certify(self, inputs: CertificationInput) -> dict:
        serialized       = inputs.model_dump_json()
        estimated_tokens = len(serialized) // 4

        if estimated_tokens > CERT_TOKEN_WARN:
            logger.warning(
                f"CertificationInput approaching budget: ~{estimated_tokens} tokens."
            )
        if estimated_tokens >= CERT_TOKEN_HARD_ASSERT:
            raise RuntimeError(
                f"CertificationInput exceeds architectural budget (~{estimated_tokens} tokens). "
                f"Raw board data or agent reports may have been leaked. "
                f"This is a strict architectural boundary."
            )

        agent = Agent(
            role="Chief QA Officer for Safety-Critical PCB Analysis",
            goal=(
                "Synthesize micro-validator outputs into a final safety certification. "
                "Pass through structured inputs — do not re-derive or re-detect."
            ),
            backstory=(
                "You are the Chief QA Officer. You receive pre-analyzed structured data from "
                "specialist micro-validators and issue the final certification. "
                "Your approval means engineers will act on this report — be rigorous."
            ),
            llm=self.llm,
            verbose=False,
        )

        task = Task(
            description=f"""Issue the final safety certification based on pre-analyzed inputs.
            
HALLUCINATIONS (pre-detected — existence + connectivity combined):
{json.dumps(inputs.hallucinations, indent=2)}

COVERAGE GAPS (Components requiring analysis that are currently completely unanalyzed):
{json.dumps(inputs.completeness_result.missing_checks, indent=2)}

SKIPPED COMPONENTS (Low-significance / passives — ok to skip, requires NO action):
{json.dumps(getattr(inputs.completeness_result, "ok_to_skip_notes", []), indent=2)}

MUST COVER (components requiring analysis):
{json.dumps(inputs.completeness_result.must_cover, indent=2)}

LOW COVERAGE AGENTS:
{json.dumps(inputs.completeness_result.low_coverage_agent_notes, indent=2)}

CONFLICTS (SE-detected — do NOT re-detect or modify):
{json.dumps(inputs.conflict_report, indent=2)}

ACTUAL AGENTS (use ONLY these names in feedback[]):
{json.dumps(inputs.all_real_agents, indent=2)}

PRIOR FEEDBACK (last 2 iterations):
{json.dumps(inputs.prior_feedback_history, indent=2)}

ACCUMULATED MUST COVER (from prior iterations):
{json.dumps(inputs.accumulated_must_cover, indent=2)}

ITERATION: {inputs.iteration + 1}

YOUR JOB:
1. Set hallucinations from the merged list above — do NOT add or remove entries.
2. Set missing_checks and must_cover from completeness result above — do NOT add or remove.
3. Set conflicts to conflict_report.conflicts — do NOT re-detect conflicts.
4. Write targeted feedback per agent — ONLY use names from ACTUAL AGENTS list.
5. Determine status:
   - "approved" if: zero hallucinations AND empty must_cover AND no conflicts AND
     accumulated_must_cover is empty or all items are now covered.
   - "needs_revision" otherwise.
6. Write chain_of_thought_reasoning explaining your synthesis.

Output as JSON matching Certification schema. feedback must be a list of plain strings formatted as 'agent_name: instruction'.""",
            expected_output="Safety certification JSON structure.",
            agent=agent,
        )

        crew = Crew(agents=[agent], tasks=[task], verbose=False)
        logger.info("CertificationAgent: compiling final certification...")

        try:
            result = crew.kickoff()
            raw    = result.raw.strip()
            if raw.startswith("```"):
                lines = raw.split("\n")
                raw   = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            res_dict = json.loads(raw)
            if "certification" in res_dict and isinstance(res_dict["certification"], dict):
                logger.info("Elevating nested 'certification' object to top-level dict keys.")
                cert_data = res_dict.pop("certification")
                for k, v in cert_data.items():
                    if k not in res_dict or not res_dict[k]:
                        res_dict[k] = v
        except Exception as e:
            logger.error(f"CertificationAgent failed: {e}")
            res_dict = {
                "status":                    "needs_revision",
                "hallucinations":            inputs.hallucinations,
                "issues":                    [f"CertificationAgent exception: {e}"],
                "conflicts":                 normalize_conflicts(inputs.conflict_report),
                "missing_checks":            inputs.completeness_result.missing_checks,
                "must_cover":                inputs.completeness_result.must_cover,
                "feedback":                  [f"All agents: re-run due to certification exception"],
                "chain_of_thought_reasoning": "",
                "certification_error":        str(e),
            }

        # Validator facts are immutable. The LLM may explain them, but it cannot
        # add, remove, or reshape safety-critical control state.
        res_dict["hallucinations"] = inputs.hallucinations
        res_dict["missing_checks"] = inputs.completeness_result.missing_checks
        res_dict["must_cover"]     = inputs.completeness_result.must_cover
        res_dict["conflicts"]      = normalize_conflicts(inputs.conflict_report)

        # Validate feedback names
        real_agent_names   = set(inputs.all_real_agents)
        validated_feedback = []
        for fb in res_dict.get("feedback", []):
            if isinstance(fb, dict):
                agent_in_fb = fb.get("agent_name", "")
                fb = f"{agent_in_fb}: {fb.get('instruction', fb.get('feedback', ''))}"
            else:
                agent_in_fb = fb.split(":")[0].strip()
            if agent_in_fb in real_agent_names:
                validated_feedback.append(fb)
            else:
                logger.warning(f"CertificationAgent feedback targets unknown agent: '{agent_in_fb}' — dropped")
        res_dict["feedback"] = validated_feedback

        return res_dict
