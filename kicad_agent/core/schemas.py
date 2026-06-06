"""
Centralized schema registry and data contracts for all multi-agent components.
Consolidates all Pydantic models used for state tracking, planning, execution, conflict detection, and validation.
"""
from typing import List, Dict, Any, Literal, Optional
from pydantic import BaseModel, Field


# ==============================================================================
# Planner Schemas
# ==============================================================================

class ContextRequest(BaseModel):
    kind: Literal["component", "net", "domain"] = Field(description="'component', 'net', or predefined 'domain' (like 'components', 'nets', 'power_nets')")
    ref: str = Field(description="The component reference (e.g. 'U1'), net name (e.g. 'VDD'), or domain name.")

class DynamicAgentDef(BaseModel):
    agent_name: str = Field(description="Unique snake_case identifier (e.g., 'power_integrity_agent').")
    role: str = Field(description="Specific engineering role (e.g., 'Power Integrity Specialist').")
    goal: str = Field(description="Clear, detailed mandate focused only on relevant components.")
    context_requests: List[ContextRequest] = Field(
        description="Authoritative slice of parsed board data (e.g., [{'kind': 'domain', 'ref': 'power_nets'}, {'kind': 'component', 'ref': 'U1'}])."
    )
    engineering_justification: str = Field(description="Why this specific agent is required for this board.")


class DynamicAgentManifest(BaseModel):
    dynamic_agents_to_spawn: List[DynamicAgentDef]
    planning_rationale: str = Field(description="Overview of board complexity and agent allocation plan.")


class ReplanResult(BaseModel):
    rationale: str
    new_agents: List[DynamicAgentDef]
    uncoverable_components: List[str] = Field(default_factory=list)


# ==============================================================================
# Agent Execution Schemas
# ==============================================================================

class TargetDef(BaseModel):
    kind: Literal["component", "net", "pin"] = Field(description="'component', 'net', or 'pin'")
    ref: str = Field(description="The component reference or net name")
    pin: Optional[str] = Field(default=None, description="Pin number if kind is 'pin'")


class AgentIssue(BaseModel):
    issue: str = Field(description="Precise description of the issue.")
    targets: List[TargetDef] = Field(
        description="List of specific components, nets, or pins this issue applies to."
    )
    impact: str = Field(description="Specific physical or electrical consequence of the issue.")


class AgentRecommendation(BaseModel):
    recommendation: str = Field(description="Concrete fix with specific values where possible.")
    targets: List[TargetDef] = Field(
        description="List of specific components, nets, or pins this recommendation applies to."
    )


class PerRefVerdict(BaseModel):
    ref: str
    verdict: Literal["reviewed_clean", "finding", "unable_to_assess"]
    evidence_ids: List[str] = Field(default_factory=list)


class AgentReport(BaseModel):
    agent_name: str
    assignment_id: str = Field(default="")
    status: Literal["issue_found", "no_issue"]
    severity: Literal["low", "medium", "high", "none"]
    chain_of_thought_reasoning: str = Field(description="Step-by-step reasoning. Grounded in actual board data.")
    issues: List[AgentIssue]
    recommendations: List[AgentRecommendation]
    per_ref_verdicts: List[PerRefVerdict] = Field(
        default_factory=list,
        description="Deterministic coverage verdict for each assigned reference."
    )


# ==============================================================================
# Strategic Engineer / Aggregation Schemas
# ==============================================================================

class IssueEntry(BaseModel):
    description:      str = Field(description="Precise description of the issue.")
    targets:          List[TargetDef] = Field(description="List of specific components, nets, or pins this issue applies to.")
    source_agent:     str = Field(description="Which agent reported this.")
    severity:         Literal["high", "medium", "low", "none"] = Field(
        description="Severity level — must be exactly one of: high, medium, low, none"
    )


class IssueSummary(BaseModel):
    critical_issues: List[IssueEntry]
    medium_issues:   List[IssueEntry]
    low_issues:      List[IssueEntry]
    dedup_notes:     str = Field(description="Notes on duplicate findings removed across agents.")


class ConflictEntry(BaseModel):
    conflict_type:      str       = Field(description="logical_contradiction | missing_implication | solution_conflict | scope_overlap")
    description:        str       = Field(description="Exact contradiction between agent outputs.")
    agents_involved:    List[str] = Field(description="Agent names whose outputs conflict.")
    targets:            List[TargetDef] = Field(description="Exact refs/nets at the center of the conflict.")
    resolution:         str       = Field(description="Engineering ruling to resolve this conflict.")
    recommendations:    List[AgentRecommendation] = Field(default_factory=list, description="Machine-actionable fixes addressing this conflict.")


class ConflictReport(BaseModel):
    conflict_detected:   bool
    conflicts:           List[ConflictEntry]
    overall_reasoning:   str
    recommended_actions: List[str]


class StrategicReport(BaseModel):
    aggregated_summary: IssueSummary
    conflict_report:    ConflictReport


class IterationPlan(BaseModel):
    agents_to_rerun:      List[str]
    updated_instructions: Dict[str, str] = Field(
        description="agent_name → specific correction instructions."
    )
    rationale:              str
    uncoverable_components: List[str] = Field(
        default_factory=list,
        description=(
            "Component refs that no available agent has the expertise to analyze. "
            "These require human review and should be noted in the final report."
        )
    )


# ==============================================================================
# Validator pipeline Schemas
# ==============================================================================

class MalformedOutput(BaseModel):
    agent_name: str
    error_message: str
    raw_output: str


class ExistenceHallucination(BaseModel):
    agent_name: str
    target: TargetDef
    verdict: str


class ConnectivityHallucination(BaseModel):
    agent_name: str
    target: TargetDef
    claim_text: str
    verdict: str


class HallucinationResult(BaseModel):
    existence_hallucinations: List[ExistenceHallucination]
    connectivity_hallucinations: List[ConnectivityHallucination]
    malformed_outputs: List[MalformedOutput] = Field(default_factory=list)


class CompletenessResult(BaseModel):
    missing_checks: List[str]
    must_cover: List[str]
    low_coverage_agent_notes: List[str]
    ok_to_skip_notes: List[str] = Field(default_factory=list)


class CertificationInput(BaseModel):
    hallucinations: List[dict]
    completeness_result: CompletenessResult
    conflict_report: dict
    all_real_agents: List[str]
    prior_feedback_history: List[dict]
    accumulated_must_cover: List[str]
    iteration: int


# ==============================================================================
# Flow State Schema
# ==============================================================================

class PCBAnalysisState(BaseModel):
    iteration: int = 0
    board_hash: Optional[str] = None
    all_agent_results: Dict[str, Any] = Field(default_factory=dict)
    superseded_agent_results: Dict[str, List[Any]] = Field(default_factory=dict)
    agent_registry: Dict[str, Any] = Field(default_factory=dict)
    stable_agents: List[str] = Field(default_factory=list)
    conflicts_history: List[Any] = Field(default_factory=list)
    validator_feedback_history: List[Any] = Field(default_factory=list)
    known_critical_issues: List[Any] = Field(default_factory=list)
    failed_agents: Dict[str, Any] = Field(default_factory=dict)
    memory_layer_data: Dict[str, Any] = Field(default_factory=dict)
    uncoverable_components: List[str] = Field(default_factory=list)
    replan_done: bool = False
    replan_pending_agents: List[Any] = Field(default_factory=list)
    must_cover_history: List[Any] = Field(default_factory=list)
