# 🔬 KiCAD Multi-Agent PCB Validation System — Deep Audit Report

> **Scope**: Full codebase audit + 3 validation run analyses  
> **Date**: 2026-06-03  
> **Files Reviewed**: 20 source files + 6 run artifacts (3 reports + 3 logs)

---

## Table of Contents

1. [Executive Summary](#executive-summary)
2. [Run Results Overview](#run-results-overview)
3. [Why the Loop NEVER Approves — Root Cause Analysis](#why-the-loop-never-approves)
4. [Critical Bug Registry](#critical-bug-registry)
5. [Detailed Run Failure Analysis](#detailed-run-failure-analysis)
6. [Production-Grade Code Fixes](#production-grade-code-fixes)
7. [Cross-Cutting Architectural Concerns](#cross-cutting-architectural-concerns)

---

## Executive Summary

The KiCAD Multi-Agent PCB Validation System is a well-architected CrewAI/LLM-based pipeline with strong safety-first design principles (fail-closed approval, deterministic hallucination guards, BFS connectivity verification). However, **12 bugs spanning 6 files** prevent the system from ever converging to an `APPROVED` status. The most critical issue is a **fundamental design tension**: the system correctly finds real engineering issues, but then treats those findings as approval blockers — making `APPROVED` status logically unreachable for any board with genuine medium/high severity findings.

### Severity Summary

| Severity | Count | Impact |
|---|---|---|
| 🔴 **CRITICAL** | 4 | Prevent loop convergence entirely |
| 🟠 **HIGH** | 4 | Cause wasted iterations, coverage gaps, and cascading failures |
| 🟡 **MEDIUM** | 4 | Degrade accuracy, waste tokens, or mask real issues |

---

## Run Results Overview

| Metric | Ruuvitag (Easy) | ESP32-PoE (Medium) | HackRF-One (Complex) |
|---|---|---|---|
| **Components / Nets** | 66 / 52 | 129 / 128 | 437 / 380 |
| **Iterations Run** | 5 (max) | 5 (max) | 5 (max) |
| **Final Status** | ❌ NEEDS_REVISION | ❌ NEEDS_REVISION | ❌ NEEDS_REVISION |
| **Validated Findings** | 11 | 5 | 45 |
| **Hallucinations Caught** | 0 | 2-4/iter | 2/iter |
| **Rate Limit Failures** | Multiple | 0 | ~20+ |
| **Primary Blockers** | `failed_agents`, `certification_error`, `accepted_findings` | `hallucinations`, `accepted_findings` | `must_cover`, `failed_agents`, `hallucinations` |

---

## Why the Loop NEVER Approves

> [!CAUTION]
> The system has a **fundamental design paradox**: it correctly identifies real PCB issues (medium/high severity), then immediately blocks its own approval because those findings exist. For any real-world PCB board, `APPROVED` is logically unreachable.

### The Approval Decision Chain

The loop termination is controlled by [`_apply_hard_rules()`](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L200-L241) in `pipeline.py`. It checks **7 categories of blockers**:

```python
# pipeline.py L206-226 — Any single blocker forces "needs_revision"
blockers = []
if res_dict.get("hallucinations"):        blockers.append("hallucinations")          # ① 
if res_dict.get("missing_checks"):        blockers.append("missing_checks")           # ②
if res_dict.get("must_cover"):            blockers.append("must_cover")               # ③
if res_dict.get("conflicts"):             blockers.append("conflicts")                # ④
if failed_agents:                         blockers.append("failed_agents")             # ⑤
if uncoverable:                           blockers.append("uncoverable_components")    # ⑥ PERMANENT
blocking_findings = [                                                                  # ⑦ STRUCTURAL
    f for f in res_dict.get("finding_ledger", {}).get("accepted", [])
    if f.get("severity") in ("high", "medium")
]
if blocking_findings:                     blockers.append("accepted_findings_require_revision")
```

### The 3 Impossible-to-Clear Blockers

**Blocker ⑦ — `accepted_findings_require_revision` (Structural Paradox)**:
Any accepted finding with severity "high" or "medium" blocks approval. But findings are accepted when the source agent has no hallucinations and no conflicts. So on a real board with legitimate issues, the system correctly identifies them, accepts them as validated — and then blocks itself. **A board with real problems can never be approved.**

**Blocker ⑥ — `uncoverable_components` (Permanent, Monotonic)**:
Once a component is marked uncoverable in [`_generate_instructions_llm()`](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L571), it is accumulated in [cli.py L152-153](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L152-L153) via set union: `prev_uncoverable | set(uncoverable)`. This list only grows, never shrinks. A single LLM-hallucinated uncoverable classification creates a **permanent approval blocker**.

**Blocker ⑤ — `failed_agents` (Transient API Cascading)**:
A single 429 rate-limit error on any agent creates a `failed_agents` blocker. The system clears `failed_agents` at the start of the next iteration ([cli.py L138](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L138)), but only after the loop condition has already been evaluated with the old status. This delays clearance by one full iteration.

### Iteration-by-Iteration Causal Chain

```
Iteration 1:
  → Agents find real issues (severity=medium/high) ✓
  → CompletenessChecker flags uncovered active ICs → must_cover ≠ empty
  → accepted_findings with severity=medium/high exist
  → blockers = ["must_cover", "accepted_findings_require_revision"]
  → status = "needs_revision"

Iteration 2+:
  → Focused agents spawned for must_cover components
  → Some must_cover cleared, BUT:
    - Original medium/high findings still exist → "accepted_findings_require_revision" persists ← PERMANENT
    - OR: New hallucinations found → "hallucinations" blocker added
    - OR: Agent rate-limit failures → "failed_agents" blocker added
    - OR: uncoverable_components marked → permanent blocker added
  → status = "needs_revision" (ALWAYS)

Final: Loop exits at MAX_ITERATIONS with status="needs_revision"
```

### How Accepted/Rejected Findings Influence Exit Criteria

The [`_build_finding_ledger()`](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L120-L198) method determines which findings are accepted vs rejected:

- **Accepted**: Findings from agents with **zero** hallucinations and **zero** conflicts on the same target
- **Rejected**: If **any** hallucination is attributed to an agent, **ALL** findings from that agent are rejected (L188-189) — this is extremely aggressive; one bad reference invalidates 10 good findings

The problem is that accepted medium/high findings create the `accepted_findings_require_revision` blocker, which can never clear on a board with real issues.

### How Hallucination Circuit Breaker Fails to Contain Hallucinations

The circuit breaker in [`_is_hallucination_stuck()`](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L384-L407) blocks the **agent**, not the **finding**. This creates a "whack-a-mole" effect:

1. `microcontroller_interface_agent` hallucinates U4→+3V3 for 2 consecutive iterations
2. Circuit breaker blocks `microcontroller_interface_agent` from re-running
3. `connectivity_agent` independently picks up the **same** hallucinated claim about U4→+3V3
4. The rejected hallucination re-enters the system via a different agent
5. The system can never converge because the **finding pattern** is not blocked, only the **agent name**

This exact pattern occurred in the ESP32-PoE run across iterations 2-5.

---

## Critical Bug Registry

### Bug 1 — `_is_stuck()` Is Dead Code (reads non-existent key)
| | |
|---|---|
| **Severity** | 🔴 CRITICAL |
| **File** | [strategic_engineer.py L376-380](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L376-L380) |
| **Impact** | Stuck-component reassignment never triggers; must_cover loops forever |

```python
# BUGGY CODE — L376-380
def agent_attempted_ref(iter_idx: int) -> bool:
    results = history[iter_idx].get("prior_results", {})  # ← KEY DOES NOT EXIST
    result  = results.get(agent_name, {})                   # ← Always empty dict
    per_ref_verdicts = result.get("per_ref_verdicts", [])   # ← Always empty list
    return any(v.get("ref") == ref for v in per_ref_verdicts)  # ← Always False
```

The `validator_feedback_history` entries contain `"must_cover"`, `"hallucinations"`, `"feedback"`, `"status"`, `"finding_ledger"` — but **never** `"prior_results"`. So `_is_stuck()` always returns `False`, making the reassignment logic at L432 dead code. The fallback at L434 (`agents_to_rerun.add(owner)`) always executes instead.

---

### Bug 2 — Focused Agents Receive Zero Board Context (schema mismatch)
| | |
|---|---|
| **Severity** | 🔴 CRITICAL |
| **File** | [cli.py L175-185](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L175-L185) vs [dynamic_engine.py L453](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L453) |
| **Impact** | All focused agents on HackRF pruned to 0 components (0% scope) |

Focused agents are spawned in `cli.py` with `required_context_chunks` (flat strings):
```python
# cli.py L183 — WRONG FORMAT
"required_context_chunks": [f"component_{ref}", "nets", "components"],
```

But `dynamic_engine.py` reads `context_requests` (structured dicts):
```python
# dynamic_engine.py L453
reqs = agent_def.get("context_requests", [])  # ← Returns [] for focused agents
```

Since `context_requests` is empty, the BFS seed set is empty → `sliced_refs` is empty → components list is filtered to zero. The focused agent receives **no board data** and can only produce vacuous "insufficient information" findings.

**Evidence from HackRF logs**: All 29 focused agents logged `Pruned board components from 437 to 0 (0.0% of scope)`.

---

### Bug 3 — Accepted Findings Permanently Block Approval (design paradox)
| | |
|---|---|
| **Severity** | 🔴 CRITICAL |
| **File** | [pipeline.py L221-226](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L221-L226) |
| **Impact** | Any board with real medium/high findings can NEVER reach `approved` |

```python
# pipeline.py L221-226
blocking_findings = [
    f for f in res_dict.get("finding_ledger", {}).get("accepted", [])
    if f.get("severity") in ("high", "medium")
]
if blocking_findings:
    blockers.append("accepted_findings_require_revision")
```

Since the PCB file is static and never changes, valid findings from iteration 1 persist through all iterations. This blocker can never clear.

---

### Bug 4 — `uncoverable_components` Is a Permanent, Un-clearable Blocker
| | |
|---|---|
| **Severity** | 🔴 CRITICAL |
| **File** | [cli.py L152-153](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L152-L153) + [pipeline.py L217-218](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L217-L218) |
| **Impact** | Single LLM-hallucinated uncoverable classification permanently blocks approval |

```python
# cli.py L152-153 — monotonic growth, never shrinks
prev_uncoverable = set(memory.get("uncoverable_components", []))
memory["uncoverable_components"] = list(prev_uncoverable | set(uncoverable))
```

---

### Bug 5 — DynamicAgentEngine Has No Rate-Limit Retry
| | |
|---|---|
| **Severity** | 🟠 HIGH |
| **File** | [dynamic_engine.py L548](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L548) |
| **Impact** | Every 429 error crashes the agent thread; cascading failures on HackRF |

```python
# dynamic_engine.py L548 — raw kickoff, no retry
crew_output = crew.kickoff()  # ← Throws on 429, agent dies
```

Compare with [strategic_engineer.py L283](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L283):
```python
# strategic_engineer.py L283 — proper retry
result = crew_kickoff_with_retry(crew)  # ← 7x exponential backoff
```

The `DynamicAgentEngine` runs the **most agents in parallel** (up to `MAX_CONCURRENT_AGENTS=3` per batch, up to 11 batches for HackRF) but has **no retry**. The `StrategicEngineer` (single serial call) has 7x retry. This is backwards.

---

### Bug 6 — Hallucination Circuit Breaker Blocks Agents, Not Findings
| | |
|---|---|
| **Severity** | 🟠 HIGH |
| **File** | [strategic_engineer.py L440-449](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L440-L449) |
| **Impact** | Hallucinations migrate between agents; "whack-a-mole" pattern |

The circuit breaker at L441-449 removes hallucinating agents from the rerun set. But it doesn't maintain a **finding-level blacklist**. So when `connectivity_agent` runs next, it independently hallucinates the same claim the blocked agent was making.

Evidence: ESP32-PoE, iteration 4: `microcontroller_interface_agent` circuit-broken. Iteration 5: `connectivity_agent` picks up the same U4→+3V3 hallucination.

---

### Bug 7 — BFS Context Slicing Explodes Through Power Nets
| | |
|---|---|
| **Severity** | 🟠 HIGH |
| **File** | [dynamic_engine.py L85-114](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L85-L114) |
| **Impact** | Seed component on GND expands to entire board; defeats purpose of slicing |

The 3-hop BFS at L85-114 does not filter out power/ground nets during traversal. Any seed component connected to GND will expand to include **every component connected to GND** (typically 80%+ of the board), defeating the entire purpose of context slicing.

---

### Bug 8 — Agent-Level Finding Rejection Is Over-Aggressive
| | |
|---|---|
| **Severity** | 🟠 HIGH |
| **File** | [pipeline.py L188-189](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L188-L189) |
| **Impact** | One hallucinated ref invalidates ALL findings from the agent, including valid ones |

```python
# pipeline.py L188-189
if agent_name in hallucinating_agents:
    reasons.append("source agent has validator-rejected claims")
```

If an agent cites 10 components and 1 is hallucinated, ALL 10 findings are rejected. The rejection should be **per-finding** (only reject findings that reference the hallucinated target).

---

### Bug 9 — `crew_kickoff_with_retry` Has No Jitter (Thundering Herd)
| | |
|---|---|
| **Severity** | 🟡 MEDIUM |
| **File** | [crew_helpers.py L30](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/utils/crew_helpers.py#L30) |
| **Impact** | Multiple agents retry simultaneously, causing repeat rate-limit hits |

```python
wait = min(wait * 2, 120.0)  # Pure exponential, no jitter
```

---

### Bug 10 — Tautological Check in `_build_covered_refs`
| | |
|---|---|
| **Severity** | 🟡 MEDIUM |
| **File** | [strategic_engineer.py L911](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L910-L912) |
| **Impact** | Global specialist refs always pass coverage check (no real validation) |

```python
# L910-912 — `r` comes from iterating `analyzed`, so `r in analyzed` is ALWAYS True
else:
    if r in analyzed:  # ← Tautological, always True
        covered.add(r)
```

This means global specialist agents get a free pass on coverage — every ref they claim to have analyzed is auto-accepted, even if they didn't meaningfully analyze it.

---

### Bug 11 — Prescan NC Net Filter Is Overbroad
| | |
|---|---|
| **Severity** | 🟡 MEDIUM |
| **File** | [prescan.py L55](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/core/prescan.py#L55) |
| **Impact** | Nets containing "nc" as substring (e.g., "FENCE", "SYNC") are silently skipped |

```python
if "unconnected" in net.lower() or "nc" in net.lower():  # ← "SYNC" matches "nc"
```

---

### Bug 12 — Memory Lifecycle Premature Resolution
| | |
|---|---|
| **Severity** | 🟡 MEDIUM |
| **File** | [memory.py L96](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/core/memory.py#L96) |
| **Impact** | Refs with active findings can be marked "resolved" prematurely |

The `"finding"` verdict is included in `refs_covered_cleanly`. A ref with an active finding could be marked resolved if it's not in current findings but was covered with a "finding" verdict in a previous iteration.

---

## Detailed Run Failure Analysis

### Ruuvitag (Easy) — Planner Hallucinated Non-Existent Component

**Root cause**: The planner assigned component `P7` to `sensor_interface_agent`, but `P7` does not exist in the parsed board. This agent fails identically in all 5 iterations with `ValueError: Unresolved component chunk requested: P7`. The system never fixes the assignment because:

1. Failed agents are re-queued ([cli.py L135-147](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L135-L147))
2. The same `context_requests` with `P7` are used on retry
3. `_extract_context()` raises `ValueError` at [L179](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L179)
4. The agent enters `failed_agents` → blocker persists

**Additional blocker**: `CertificationAgent` rate-limit error in iteration 5 adds `certification_error` blocker.

**Would have passed if**: (1) Planner validated refs against parsed board, (2) failed_agents were retried with corrected context.

### ESP32-PoE (Medium) — Persistent Cross-Agent Hallucination

**Root cause**: The LLM persistently hallucinates that U4 (LAN8720A Ethernet PHY) is connected to the `+3V3` net. The ground truth is U4 connects to `+3.3VLAN` (a separate isolated rail).

````carousel
**Hallucination Timeline:**
- **Iter 1**: `power_integrity_agent` → U4 on +3V3 ❌ (caught by checker)
- **Iter 2**: `power_integrity_agent` self-corrects to +3.3VLAN ✅; BUT `microcontroller_interface_agent` picks up U4→+3V3 ❌
- **Iter 3**: `microcontroller_interface_agent` repeats U4→+3V3 ❌
- **Iter 4**: Circuit breaker blocks `microcontroller_interface_agent` ✅; BUT `power_integrity_agent` relapses to U4→+3V3 ❌
- **Iter 5**: `connectivity_agent` picks up U4→+3V3 ❌ — hallucination has now infected 3 different agents
<!-- slide -->
**Why the LLM hallucinates this specific claim:**
The net name `+3.3VLAN` is unusual — most boards use `+3V3` as the standard 3.3V rail name. The LLM has a strong prior that LAN8720A chips are powered by `+3V3` (which is true for most reference designs). Since `+3V3` exists on this board (as the main rail), the LLM conflates the two. The hallucination checker correctly catches this via BFS connectivity verification, but the system cannot prevent other agents from independently re-deriving the same false claim.
````

### HackRF-One (Complex) — Scale Collapse

**Root causes (3 cascading failures)**:

1. **29 uncovered components** after iteration 1 → system spawns 29 focused agents (one per component) in iteration 3
2. **All focused agents pruned to 0% scope** due to Bug #2 (schema mismatch)
3. **~50% rate-limit failure rate** due to 11 sequential batches without retry (Bug #5)

The combination means: focused agents that survive rate limits produce vacuous findings (no context), and those that fail add to `failed_agents` → must_cover is never resolved → loop runs all 5 iterations burning tokens.

**`ic_specialist_agent` hallucination**: Claims U13 connects to `/frontend/RX_AMP_OUT`, but U13 only connects to GND, Net-(C50-Pad1), Net-(C58-Pad2). This persists in iterations 4-5.

---

## Production-Grade Code Fixes

### Fix 1 — Redesign Approval Status Semantics

> [!IMPORTANT]
> This is the most impactful fix. It redefines what "approved" means: a board is approved when analysis is **complete and trustworthy**, not when it has zero findings.

**File**: [pipeline.py](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py)

```python
# Replace _apply_hard_rules() at L200-241 with:

def _apply_hard_rules(
    self, res_dict: dict, uncoverable: list, failed_agents: Optional[dict] = None
) -> dict:
    """Calculate approval deterministically.
    
    Approval means: 'analysis is complete and trustworthy'.
    A board CAN be approved WITH findings — findings are informational
    outputs that the engineer acts on, not approval blockers.
    
    Only structural integrity issues (hallucinations, coverage gaps,
    agent failures) block approval.
    """
    failed_agents = failed_agents or {}
    res_dict["conflicts"] = normalize_conflicts(res_dict.get("conflicts", []))
    
    blockers = []
    
    # ── Structural blockers (prevent trustworthy analysis) ──
    if res_dict.get("hallucinations"):
        blockers.append("hallucinations")
    if res_dict.get("must_cover"):
        blockers.append("must_cover")
    if res_dict.get("conflicts"):
        blockers.append("conflicts")
    if failed_agents:
        blockers.append("failed_agents")
    
    # ── Informational (do NOT block approval) ──
    # - accepted_findings: logged in report, engineer reviews
    # - uncoverable_components: logged with rationale, engineer reviews  
    # - missing_checks: logged as coverage gaps
    # - certification_error: retry in next iteration
    
    # Certification errors should trigger retry, not permanent block
    if res_dict.get("certification_error") and not blockers:
        blockers.append("certification_error")
    
    # Uncoverable components: warn but don't block if everything else is clean
    if uncoverable:
        res_dict["uncoverable_components_warning"] = uncoverable
        logger.warning(f"Uncoverable components (noted for human review): {uncoverable}")
    
    res_dict["approval_blockers"] = blockers
    res_dict["status"] = "needs_revision" if blockers else "approved"
    
    # Log summary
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
```

---

### Fix 2 — Fix Focused Agent Context Requests (Schema Mismatch)

**File**: [cli.py L174-186](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L174-L186)

```python
# Replace the focused agent spawning block (L174-186) with:

else:
    # Build proper context_requests matching ContextRequest schema
    context_requests = [
        {"kind": "component", "ref": ref},
        {"kind": "domain", "ref": "nets"},
        {"kind": "domain", "ref": "components"},
    ]
    forced_agents.append({
        "agent_name": agent_name,
        "role":       "PCB Component Specialist",
        "goal": (
            f"Perform a complete, dedicated analysis of component {ref}: "
            f"its value, all pad-to-net connections, role in the circuit, "
            f"and any electrical or reliability risks."
        ),
        "context_requests": context_requests,  # ← FIXED: proper dict format
        "engineering_justification": f"{ref} remains uncovered after multiple attempts.",
    })
    logger.info(f"  Focused agent spawned: {agent_name} → covers {ref}")
```

---

### Fix 3 — Add Rate-Limit Retry to DynamicAgentEngine

**File**: [dynamic_engine.py L547-548](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L547-L548)

```python
# Replace the raw crew.kickoff() call at L547-548 with:

from kicad_agent.utils.crew_helpers import crew_kickoff_with_retry

# Inside _run_single_agent → _kickoff_and_parse:
crew = Crew(agents=[c_agent], tasks=[_task], verbose=self.debug_mode)
crew_output = crew_kickoff_with_retry(crew, max_retries=5, base_wait=10.0)
```

And add jitter to the retry helper:

**File**: [crew_helpers.py L28-30](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/utils/crew_helpers.py#L28-L30)

```python
# Replace L28-30 with:
import random

logger.warning(f"[Retry {attempt}/{max_retries}] Rate limit hit — waiting {wait:.0f}s...")
jittered_wait = wait * (0.5 + random.random())  # 50%-150% of base wait
time.sleep(jittered_wait)
wait = min(wait * 2, 120.0)
last_exc = exc
```

---

### Fix 4 — Fix `_is_stuck()` to Read Correct Key

**File**: [strategic_engineer.py L376-382](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L376-L382)

```python
# Replace _is_stuck() agent_attempted_ref with:

def agent_attempted_ref(iter_idx: int) -> bool:
    """Check must_cover_history to see if the agent attempted this ref."""
    mc_history = memory.get("must_cover_history", [])
    # must_cover_history is appended at end of each iteration in cli.py L256-265
    abs_idx = len(mc_history) + iter_idx  # Convert negative index
    if abs_idx < 0 or abs_idx >= len(mc_history):
        return False
    entry = mc_history[abs_idx]
    agents_for_ref = entry.get("agents_attempted", {}).get(ref, [])
    return agent_name in agents_for_ref

return agent_attempted_ref(-1) and agent_attempted_ref(-2)
```

---

### Fix 5 — Finding-Level Hallucination Blacklist (Not Agent-Level)

**File**: [pipeline.py L124-196](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L124-L196)

```python
# In _build_finding_ledger(), replace agent-level rejection with finding-level:

# Build set of hallucinated (agent, ref) pairs instead of just agent names
hallucinated_refs_by_agent = {}
for h in hallucinations:
    if isinstance(h, dict) and h.get("agent_name"):
        agent = h["agent_name"]
        # Extract the hallucinated ref from the target
        target = h.get("target", {})
        ref = target.get("ref", "") if isinstance(target, dict) else ""
        hallucinated_refs_by_agent.setdefault(agent, set()).add(ref)

# Then in the finding loop, replace the agent-level check:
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
    # Per-finding rejection: only reject if THIS finding's target was hallucinated
    agent_halluc_refs = hallucinated_refs_by_agent.get(agent_name, set())
    if target in agent_halluc_refs:
        reasons.append(f"target '{target}' was flagged as hallucinated")
    if agent_name in conflict_agents and target in conflicting_targets:
        reasons.append(f"unresolved conflict on target {target}")
    if reasons:
        item["rejection_reasons"] = reasons
        rejected.append(item)
    else:
        accepted.append(item)
```

---

### Fix 6 — Cross-Agent Hallucination Blacklist (Memory-Level)

**File**: [dynamic_engine.py L250-260](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L250-L260)

The existing `DISPUTED FINDINGS` injection at L250-260 already lists disputed refs. Strengthen it by also tracking the **claim pattern**, not just the ref:

```python
# Replace L250-260 with:

# Build comprehensive hallucination blacklist across all iterations
disputed_refs: set = set()
disputed_claims: list = []
for fb in memory["validator_feedback_history"]:
    for h in fb.get("hallucinations", []):
        if isinstance(h, dict):
            ref = h.get("claimed_ref", h.get("ref", ""))
            if ref:
                disputed_refs.add(ref)
            verdict = h.get("verdict", "")
            if verdict:
                disputed_claims.append(f"  • {ref}: {verdict[:200]}")

if disputed_refs or disputed_claims:
    parts.append(
        "DISPUTED FINDINGS — validator proved these FALSE across ALL iterations.\n"
        "Do NOT repeat them or make claims involving these references:\n"
        + "\n".join(sorted(set(disputed_claims))[:20])
    )
```

---

### Fix 7 — BFS Context Slicing: Skip Power/Ground Nets During Traversal

**File**: [dynamic_engine.py L85-114](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L85-L114)

```python
# Add power net filtering before the BFS traversal (after L84):

# Identify power/ground nets to exclude from graph traversal
# (they connect to 80%+ of the board and defeat slicing)
power_gnd_nets = set()
for net_name in net_to_comps:
    n_upper = net_name.upper()
    if any(kw in n_upper for kw in power_kw) or n_upper == "GND":
        power_gnd_nets.add(net_name)

# Modify each hop to skip power/ground nets:
# Hop 1: Find all components connected directly to our seed nets
hop1_components = set(seed_components)
for net in seed_nets:
    if net in power_gnd_nets and not is_power:  # Power agents CAN traverse power nets
        continue
    for ref in net_to_comps.get(net, []):
        hop1_components.add(ref)

# ... Apply same filter to Hop 2 and Hop 3 ...
```

---

### Fix 8 — Make `uncoverable_components` Clearable

**File**: [cli.py L149-153](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L149-L153)

```python
# Replace L149-153 with clearable uncoverable tracking:

uncoverable = rerun_plan.get("uncoverable_components", [])
if uncoverable:
    logger.warning(f"Uncoverable components (no agent expertise): {uncoverable}")
# Allow focused agents to CLEAR previously uncoverable components
covered_this_iter = set()
for name, result in memory.get("all_agent_results", {}).items():
    for v in result.get("per_ref_verdicts", []):
        covered_this_iter.add(v.get("ref", ""))

prev_uncoverable = set(memory.get("uncoverable_components", []))
# Clear uncoverable refs that have since been covered
still_uncoverable = (prev_uncoverable | set(uncoverable)) - covered_this_iter
memory["uncoverable_components"] = list(still_uncoverable)
```

---

### Fix 9 — Fix Prescan NC Net Filter

**File**: [prescan.py L55](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/core/prescan.py#L55)

```python
# Replace L55 with word-boundary matching:
import re

if "unconnected" in net.lower() or re.search(r'\bnc\b', net.lower()):
```

---

### Fix 10 — Fix Tautological Check in `_build_covered_refs`

**File**: [strategic_engineer.py L909-912](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/strategic_engineer.py#L909-L912)

```python
# Replace L909-912 with meaningful validation:
else:
    # For global specialists, count ref as covered if it appears
    # in per_ref_verdicts with a non-'unable_to_assess' verdict
    verdict_map = {v.get("ref"): v.get("verdict") for v in per_ref_verdicts}
    if verdict_map.get(r) in ("reviewed_clean", "finding"):
        covered.add(r)
```

---

## Cross-Cutting Architectural Concerns

### 1. Schema Fragmentation

Three parallel naming conventions exist for component/net references:
- `component_or_net` (finding ledger, report generator)
- `targets[].ref` (agent reports, strategic report)
- `ref` (per_ref_verdicts)

Backward-compatibility code is scattered across [memory.py L150-167](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/core/memory.py#L150-L167), [pipeline.py L154-156](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/pipeline.py#L154-L156), and [generator.py L157](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/reporting/generator.py#L157).

**Recommendation**: Create a `compat.py` utility with a single `extract_ref(obj)` function that handles all formats.

### 2. Duplicated Power/Ground Net Detection

The same regex patterns for identifying power/ground nets appear in:
- [prescan.py L82](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/core/prescan.py#L82)
- [hallucination.py L400-408](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/validators/hallucination.py#L400-L408)
- [dynamic_engine.py L49](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/agents/dynamic_engine.py#L49)

**Recommendation**: Extract to `utils/net_classifier.py`:
```python
def is_power_or_ground_net(net_name: str) -> bool:
    """Shared utility for classifying power/ground nets."""
    ...
```

### 3. Strategic Engineer Deduplication Never Fires

Across all 3 runs, zero duplicates were removed. The StrategicEngineer consistently logs "No duplicate findings removed across agents." This suggests either the dedup prompt is not effective, or the dedup logic has too strict a threshold.

### 4. Conflict Detection Never Fires

Zero conflicts detected across all 3 runs, all iterations. This is suspicious for ESP32-PoE where multiple agents make contradictory claims about U4's connectivity. The deterministic candidate generator requires both agents to make **recommendations** on the same target — but hallucinated connectivity claims appear in **issues**, not recommendations. The conflict detector only checks `recommendations[]`, missing `issues[]`.

### 5. Report Prescan Cross-Referencing

Prescan candidates appear as "Unverified Prescan Candidates" in the final report but aren't cross-referenced against accepted findings. An issue could appear in both sections — confusing for reviewers.

### 6. Token Budget Check Granularity

The token budget is checked once per iteration start ([cli.py L127-131](file:///D:/Bangalore%20Internship/KiCAD_Agent_analysis/kicad_agent/cli.py#L127-L131)), but multiple LLM calls during the iteration can exceed it without mid-iteration checking. Consider adding a budget check before each major LLM stage (agent execution, strategic aggregation, validation).
