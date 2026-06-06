# Fresh Runtime Audit: KiCad Multi-Agent CLI

Date: 2026-05-31

This is the authoritative audit document for the current CLI project. `CODEX_ARCHITECTURE_AUDIT.md` is retained only as a superseded-document notice.

## Implementation Status

The first remediation pass was implemented on 2026-05-31:

1. Empty conflict reports are normalized to a canonical list.
2. Approval is calculated deterministically and fails closed on unresolved blockers.
3. Focused-agent definitions persist in a run-scoped registry and can be rerun.
4. Reports are explicitly superseded before rerun and stale disk reports cannot reactivate.
5. Final Markdown is rendered deterministically from the validator-approved finding ledger only.

Regression verification after this pass: `103 passed`. The fresh boards still need to be rerun before comparing runtime convergence and report quality.

## Coding-Agent Handoff

Use this section as the execution checklist. The detailed sections below retain the original fresh-run evidence and explain why each task exists.

### Current Status Matrix

| ID | Issue | Status | Next agent action |
| --- | --- | --- | --- |
| F1 | Empty conflict object prevents convergence | Fixed in code; runtime verification required | Run fresh boards and confirm empty nested conflicts serialize as `conflicts: []`. |
| F2 | Approval logic is fail-open | Fixed in code; runtime verification required | Run regressions and confirm every blocker forces `needs_revision`. |
| F3 | Focused agents disappear on rerun | Fixed in code; runtime verification required | Force a focused-agent rerun and inspect `agent_registry`. |
| F4 | Stale reports remain active after rerun | Fixed in code; runtime verification required | Force a rerun failure and confirm stale disk JSON is not reactivated. |
| F5 | Raw or rejected findings reach final Markdown | Fixed in code; runtime verification required | Inspect generated Markdown and confirm rejected descriptions/actions are excluded. |
| R1 | Coverage semantics use model-declared scope incorrectly | Not fixed | Implement deterministic assignments and per-ref verdicts. |
| R2 | Hallucination schema uses free-text targets and records duplicates | Not fixed | Add typed targets, semantic validation, retry/quarantine, and stable assertion IDs. |
| R3 | Memory lifecycle leaks unrelated and resolved findings | Not fixed | Rework lifecycle keys, filtering, and resolution state. |
| R4 | Conflict candidates are overly broad and can explode | Not fixed | Normalize typed actions, dedupe compatible recommendations, and bound history. |
| R5 | Specialist context is oversized and string-truncated | Not fixed | Build bounded structured evidence packets and remove raw string truncation. |
| R6 | Planner context chunks are free-form and silently ignored | Not fixed | Validate chunks against a typed resolver and fail visibly. |
| R7 | Prescan candidates are merged or described too strongly | Partly fixed for publication | Keep candidates out of accepted findings until evidence validation exists. |
| R8 | Token accounting reports misleading zero values | Not fixed | Adapt usage extraction and represent unavailable metrics as `unknown`. |
| R9 | Debug logging is oversized and may capture prompts | Not fixed | Disable debug by default and sanitize client logging. |
| R10 | Physical-layout capability is overstated | Not fixed | Rename logical guard and clearly mark unsupported geometry checks. |
| R11 | Completeness filtering can hide important connectors and passives | Partly fixed | Prefix stripping after certification was removed; completeness classification still needs redesign. |
| R12 | Built wheel omits runtime subpackages | Not fixed | Add package discovery and clean-install smoke test. |
| R13 | Provider configuration and documentation are misleading | Not fixed | Make credentials provider-aware and update claims after measured reruns. |
| R14 | Iteration snapshots do not persist normalized workflow state | Not fixed | Save sanitized `analysis_state.json` each iteration. |

### Fixed Items: Code Locations

The following changes are implemented but must be verified using new runtime runs:

| ID | Implemented change | Main files |
| --- | --- | --- |
| F1 | `normalize_conflicts()` converts a conflict report or list into the canonical conflict list. Validator facts overwrite any reshaped LLM output. | `kicad_agent/agents/validators/certification.py`, `kicad_agent/agents/validators/pipeline.py` |
| F2 | `_apply_hard_rules()` computes approval deterministically. Any hallucination, missing check, `must_cover`, conflict, failed agent, uncoverable component, certification error, or accepted actionable finding blocks approval. The CLI approval shortcut and prefix-based `must_cover` stripping were removed. | `kicad_agent/agents/validators/pipeline.py`, `kicad_agent/cli.py`, `kicad_agent/config.py` |
| F3 | `agent_registry` persists planner, replanned, and focused agent definitions for later reruns. Rerun routing reads registry scope. | `kicad_agent/core/schemas.py`, `kicad_agent/agents/dynamic_engine.py`, `kicad_agent/agents/strategic_engineer.py`, `kicad_agent/cli.py` |
| F4 | Active reports are moved to `superseded_agent_results` before rerun. Strategic aggregation uses in-memory active reports whenever memory exists, even if the active map is empty, so stale disk JSON cannot reactivate after a failed rerun. | `kicad_agent/core/schemas.py`, `kicad_agent/agents/dynamic_engine.py`, `kicad_agent/agents/strategic_engineer.py` |
| F5 | Validator builds `finding_ledger.accepted` and `.rejected`. Markdown rendering is deterministic and reads only accepted findings for publishable findings/actions. Rejected items are shown only as excluded IDs, targets, sources, and reasons. Raw specialist prose and raw prescan findings are not published as actions. | `kicad_agent/agents/validators/pipeline.py`, `kicad_agent/reporting/generator.py` |

### Fixed Items: Verification Instructions

Run these local checks first:

```powershell
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache-handoff'
uv run pytest tests -q
uv run python -m compileall -q kicad_agent tests
uv run python -m kicad_agent.cli --help
```

Expected baseline:

```text
103 passed
compileall exits 0
CLI help exits 0
```

Then rerun at least the two small boards and one large board:

```powershell
uv run python -m kicad_agent.cli --pcb "<path-to-ruuvitag_revb71.kicad_pcb>"
uv run python -m kicad_agent.cli --pcb "<path-to-ruuvitag_revb8.kicad_pcb>"
uv run python -m kicad_agent.cli --pcb "<path-to-hackrf-one.kicad_pcb>"
```

For each new run, inspect:

```text
runs/<board>/<run_id>/safety_certification.json
runs/<board>/<run_id>/pcb_analysis_report.md
runs/<board>/<run_id>/iter_*/safety_certification.json
runs/<board>/<run_id>/iter_*/agent_reports/
```

Runtime acceptance criteria:

1. `conflicts` is always a JSON list. An empty conflict report becomes `"conflicts": []`.
2. `approval_blockers` explains why any iteration remains `needs_revision`.
3. A non-empty `must_cover` list blocks approval even when it contains one item.
4. Focused agents can appear again in later iterations through `agent_registry`.
5. A rerun failure leaves no stale report active in validator or strategic context.
6. Markdown accepted findings and checklist actions come only from `finding_ledger.accepted`.
7. Rejected descriptions and rejected actions do not appear as publishable content.
8. Prescan output appears only as unverified candidate counts.

Relevant regression tests:

```text
tests/unit/test_workflow_safety_controls.py
```

### Remaining Work: File-Level Instructions

#### R1. Replace model-declared coverage with deterministic assignments

Files:

- `kicad_agent/agents/dynamic_engine.py`
- `kicad_agent/agents/strategic_engineer.py`
- `kicad_agent/core/schemas.py`

Implementation:

1. Create a stable assignment ID for every agent execution.
2. Store deterministic `assigned_refs` before invoking the LLM.
3. Replace free-form coverage interpretation with a per-ref output:

```json
{"ref": "U5", "verdict": "reviewed_clean | finding | unable_to_assess", "evidence_ids": []}
```

4. Validate every returned ref against `assigned_refs` and the parsed board.
5. Calculate completeness from validated per-ref verdicts, not issue citations or model-generated `components_analyzed`.

Required tests:

- An agent that reviews `U1`, `U2`, and `U3` but reports an issue only on `U1` still covers all three refs.
- An agent cannot claim coverage for `NOT_ON_BOARD`.
- `unable_to_assess` remains visible and blocks clean approval when mandatory.

#### R2. Add typed finding targets and deduplicate assertions

Files:

- `kicad_agent/core/schemas.py`
- `kicad_agent/agents/dynamic_engine.py`
- `kicad_agent/agents/validators/hallucination.py`
- `kicad_agent/agents/validators/pipeline.py`

Implementation:

1. Replace single free-text target strings with typed target lists:

```json
{"targets": [{"kind": "component", "ref": "U5"}, {"kind": "pin", "ref": "U5", "pin": "7"}]}
```

2. Validate canonical component, net, and pin references before recording findings.
3. Retry malformed LLM output with concise schema feedback.
4. Quarantine output after the retry limit.
5. Deduplicate findings using normalized stable assertion IDs.
6. Separate malformed output from genuine unsupported-reference hallucinations.

Required tests:

- Combined string targets such as `"U1 and U2"` are rejected.
- Duplicate assertions from issue and recommendation fields collapse to one ledger item.
- Unsupported refs cannot enter active memory.

#### R3. Repair memory lifecycle isolation and resolution

Files:

- `kicad_agent/core/memory.py`
- `kicad_agent/agents/dynamic_engine.py`
- `kicad_agent/core/schemas.py`

Implementation:

1. Key lifecycle entries by finding ID, assignment ID, and target instead of target alone.
2. Track `first_seen_iteration`, `last_seen_iteration`, `status`, and `resolved_iteration`.
3. Filter injected memory by agent domain and current assignment scope.
4. Resolve a previous finding when a successful reassessment no longer returns it.
5. Do not inject unrelated or resolved issues as current facts.

Required tests:

- Agent A does not receive Agent B's unrelated finding.
- A clean rerun resolves an older issue.
- Resolved issues do not appear as persisting context.

#### R4. Normalize conflict actions and bound conflict history

Files:

- `kicad_agent/agents/strategic_engineer.py`
- `kicad_agent/core/schemas.py`

Implementation:

1. Convert recommendations into normalized typed actions.
2. Deduplicate identical actions and coalesce compatible actions.
3. Generate conflict candidates only for structurally incompatible actions.
4. Pass a bounded typed history summary instead of accumulating raw conflict prose.

Required tests:

- Identical decoupling recommendations do not create a conflict candidate.
- Compatible regulator-review recommendations do not create a conflict candidate.
- A real incompatible action pair still creates one candidate.

#### R5. Build bounded structured evidence packets

Files:

- `kicad_agent/agents/dynamic_engine.py`
- `kicad_agent/config.py`

Implementation:

1. Slice the source object before JSON serialization.
2. Remove full-board `net_connectivity` and `component_nets` from specialist packets.
3. Include only assigned components, directly relevant nets, bounded neighbors, and evidence IDs.
4. Reject and replan oversized packets.
5. Remove middle-of-string JSON truncation.

Required tests:

- Serialized specialist packets remain valid JSON.
- Packet size stays below the configured budget.
- Large-board packets do not include unrelated full-board maps.

#### R6. Validate planner context chunks

Files:

- `kicad_agent/core/schemas.py`
- `kicad_agent/agents/planner.py`
- `kicad_agent/agents/dynamic_engine.py`

Implementation:

1. Replace arbitrary chunk strings with a typed resolver contract.
2. Resolve every requested component and net before agent execution.
3. Treat unknown chunks as planning errors requiring retry or explicit failure.
4. Log unresolved chunks in the run artifacts.

Required tests:

- `component_P7` fails visibly when `P7` is absent.
- Unsupported values such as `ic_u1` cannot be silently ignored.

#### R7. Keep prescan results as candidates until validated

Files:

- `kicad_agent/core/prescan.py`
- `kicad_agent/reporting/generator.py`

Implementation:

1. Rename prescan output conceptually to candidates.
2. Add rule ID, evidence, confidence, and limitations.
3. Do not escalate single-pin nets, decoupling placement, or unused pins to verified findings without required evidence.
4. Continue rendering only candidate counts until a validation stage exists.

Required tests:

- Prescan candidate descriptions never appear in accepted actions by default.

#### R8. Fix token accounting

Files:

- `kicad_agent/agents/dynamic_engine.py`
- `kicad_agent/core/tracer.py`

Implementation:

1. Inspect the actual CrewAI response usage object.
2. Extract supported token metrics explicitly.
3. Store `unknown` or `null` when usage is unavailable, never a misleading zero.
4. Add aggregate summary handling for unavailable usage.

Required tests:

- A fake response with known usage produces the expected totals.
- Missing usage serializes as unknown.

#### R9. Reduce and sanitize logging

Files:

- `kicad_agent/config.py`
- `kicad_agent/utils/logging.py`

Implementation:

1. Default `DEBUG_MODE` to `false`.
2. Raise third-party client logger thresholds.
3. Avoid recording raw prompt bodies by default.
4. Log prompt hash, assignment ID, evidence IDs, and lengths instead.
5. Make sanitized prompt capture an explicit diagnostic switch.

Required tests:

- Default startup does not enable debug.
- Log files do not contain full prompt payloads in normal mode.

#### R10. Rename or implement physical-layout checks

Files:

- `kicad_agent/agents/parser.py`
- `kicad_agent/agents/validators/hallucination.py`
- `README.md`

Implementation:

1. Rename current connectivity validation to logical reachability or logical net-membership validation.
2. Stop claiming physical-route accuracy.
3. If physical analysis is required later, parse pad geometry, zones, rules, and copper continuity and import KiCad CLI DRC output.
4. Mark unsupported physical checks explicitly in the report.

Required tests:

- Logical connectivity output is never labeled physical verification.

#### R11. Redesign remaining completeness filtering

Files:

- `kicad_agent/agents/validators/completeness.py`
- `kicad_agent/agents/strategic_engineer.py`

Implementation:

1. Use `raw_component_nets` for completeness classification.
2. Do not auto-skip passives globally.
3. Group passives into bounded functional blocks where possible.
4. Classify connectors by verified metadata and nets, not prefix alone.

Required tests:

- Important connectors remain visible even when filtered cited maps omit them.
- RF and power passives can be marked mandatory when their circuit role requires analysis.

#### R12. Fix installed package discovery

Files:

- `pyproject.toml`
- package directories under `kicad_agent/`

Implementation:

1. Replace `packages = ["kicad_agent"]` with setuptools package discovery.
2. Ensure runtime subpackages are included.
3. Build a wheel and inspect contents.
4. Install the wheel into a clean environment and run `kicad-agent --help`.

Required test:

- Clean-installed CLI imports `agents`, `core`, `reporting`, and `utils`.

#### R13. Make provider configuration explicit and refresh documentation

Files:

- `kicad_agent/config.py`
- `.env.example`
- `README.md`
- `PROJECT_ARCHITECTURE_GUIDE.md`

Implementation:

1. Select credentials and base URL from the configured provider.
2. Validate required environment variables at startup.
3. Remove claims about prompt size, route accuracy, and test completeness until benchmarked.
4. Replace obsolete `python main.py` instructions with the actual CLI entry point.

Required tests:

- Provider-specific configuration does not overwrite unrelated credentials.
- Documentation commands start the CLI successfully.

#### R14. Persist sanitized iteration state

Files:

- `kicad_agent/cli.py`
- `kicad_agent/core/schemas.py`

Implementation:

1. Save `analysis_state.json` per iteration.
2. Include registry, assignments, active reports, superseded report metadata, accepted findings, rejected finding metadata, blockers, and lifecycle status.
3. Exclude secrets, raw prompt bodies, and hidden chain-of-thought.

Required tests:

- Snapshot includes enough information to explain convergence blockers.
- Snapshot excludes prompt payloads and secrets.

### Next-Agent Implementation Order

Implement the remaining work in this order:

1. Run fresh runtime verification for F1-F5.
2. Implement R1 and R2 together.
3. Implement R3.
4. Implement R4, R5, and R6.
5. Implement R7 through R9.
6. Implement R10 through R14.
7. Rerun all six representative boards and update this document with measured results.

## 1. Scope

This audit is limited to the command-line analysis workflow and its Markdown report output. It does not evaluate or propose a website or frontend.

The `runs/` directory was recreated before this audit. The findings below are based on the six fresh runs currently present:

| Board | Run ID | Components | Nets | Iterations | Final status | Logged events | Logged tokens |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: |
| ESP32-PoE_Rev_M | `b75e6fa29f9c` | 142 | 120 | 5 | `needs_revision` | 29 | 0 |
| ESP32-PoE_Rev_M1 | `eae47539e193` | 142 | 120 | 5 | `needs_revision` | 24 | 0 |
| hackrf-one | `9be90499c2d8` | 437 | 380 | 5 | `needs_revision` | 46 | 0 |
| marzipan | `5d4619aed451` | 432 | 379 | 5 | `needs_revision` | 46 | 0 |
| ruuvitag_revb71 | `0ed4b08fac9a` | 64 | 39 | 5 | `needs_revision` | 29 | 0 |
| ruuvitag_revb8 | `da2a2dda137a` | 66 | 52 | 5 | `needs_revision` | 22 | 0 |

The implementation was inspected against those artifacts. I also executed the focused test suite and a direct semantic probe of the memory layer.

## 2. Executive Result

The CLI is not ready to produce a professionally trustworthy PCB analysis report.

All six fresh boards stop after five iterations with `needs_revision`, including the small boards. This is not evidence that every PCB truly needs five rounds of engineering work. The workflow has deterministic defects that can prevent convergence even when the agents report no actual conflicts. Large boards then amplify those defects through stale agent reports, invalid coverage semantics, oversized prompts, repeated hallucination records, and conflict candidate explosion.

The correct objective is not to make the LLM sound more responsible. No LLM workflow can guarantee 100 percent correctness. The professional objective is to make the pipeline fail closed:

1. Publish only claims supported by validated evidence.
2. Quarantine malformed or unsupported LLM output.
3. Let deterministic code control workflow state and approval.
4. Use the LLM only for bounded engineering interpretation.
5. Require human review where the source files cannot prove a claim.

## 3. Why Every Run Reaches Five Iterations

There is no single cause. The following defects form a loop.

### 3.1 P0: An empty conflict report is treated as a conflict

The conflict detector returns a structured object:

```json
{
  "conflict_detected": false,
  "conflicts": [],
  "overall_reasoning": "...",
  "recommended_actions": []
}
```

The certification prompt asks the model to pass that `conflict_report` through unchanged. The saved certification output therefore places the whole object inside its `conflicts` field instead of placing only the nested list there.

The CLI then calculates:

```python
no_conflicts = not validator_feedback.get("conflicts", [])
```

A non-empty dictionary is truthy even when its nested `conflict_detected` is `false` and its nested `conflicts` list is empty. This makes `no_conflicts` false.

This was reproduced across the fresh runs. In `ESP32-PoE_Rev_M1`, every iteration had:

```text
cert_conflicts_truthy=True
nested_conflict_detected=False
nested_conflicts_count=0
would_cli_no_conflicts=False
```

The workflow therefore cannot satisfy its own convergence condition.

Relevant code:

- `kicad_agent/cli.py:204`
- `kicad_agent/agents/validators/pipeline.py:91`
- `kicad_agent/agents/validators/certification.py:85`
- `kicad_agent/agents/validators/certification.py:127-136`

Required correction:

- Define a typed `ConflictReport` model.
- Store `conflicts` as a list, never as an arbitrary dictionary.
- Determine convergence and certification status in Python.
- Treat certification prose as an explanation, not as control state.

### 3.2 P0: Coverage is inferred from the wrong signal

Coverage currently depends on a model-generated `components_analyzed` list and the content of each report. For a non-focused agent:

- `no_issue` can mark its declared analyzed scope as covered.
- `issue_found` often marks only cited issue targets as covered.

This is semantically wrong. An agent can inspect many components, find one rail issue, and cause the remaining inspected components to be treated as unreviewed. The completeness checker then requests focused agents for components that may already have been analyzed.

This occurred on `hackrf-one`: the IC integration agent analyzed many IC references but cited `VCC` findings. The next round spawned a large number of focused agents because the inspected ICs were not considered covered.

The opposite failure is also possible: the model can declare a nonexistent reference in `components_analyzed`, and the coverage builder can accept it unless separately validated.

Relevant code:

- `kicad_agent/agents/strategic_engineer.py:818-865`
- `kicad_agent/agents/validators/completeness.py:37-40`
- `kicad_agent/cli.py:237-245`

Required correction:

- Assign analysis scope deterministically before the agent runs.
- Require a typed verdict per assigned reference:

```json
{
  "ref": "U5",
  "verdict": "reviewed_clean | finding | unable_to_assess",
  "evidence_ids": ["..."],
  "finding_ids": ["..."]
}
```

- Validate every returned reference against the parsed board.
- Do not infer reviewed scope from recommendation text.

### 3.3 P0: Focused agents are spawned but not reliably rerun

The CLI creates focused agent definitions for uncovered references. On later iterations, it may request a rerun by agent name. The execution engine filters rerun names against the persisted planner manifest, but dynamically created focused agent definitions are not persisted in that manifest.

The result is an inconsistent lifecycle:

1. A focused agent is spawned once.
2. Its report remains in shared state.
3. The validator continues to see the report.
4. A later rerun request cannot reconstruct the focused agent.
5. The stale report continues to influence hallucination, completeness, conflict, and certification decisions.

Fresh evidence:

| Board | Focused agents run by iteration |
| --- | --- |
| ESP32-PoE_Rev_M | `0, 0, 8, 0, 3` |
| ESP32-PoE_Rev_M1 | `0, 0, 7, 0, 0` |
| hackrf-one | `0, 0, 32, 0, 0` |
| marzipan | `0, 0, 21, 2, 9` |
| ruuvitag_revb71 | `0, 0, 1, 0, 4` |
| ruuvitag_revb8 | `0, 0, 0, 0, 3` |

`hackrf-one` is the clearest example: 32 focused agents were introduced in iteration 3, none were rerun in iterations 4 or 5, and the hallucination count stayed at 44.

Relevant code:

- `kicad_agent/cli.py:134-145`
- `kicad_agent/agents/dynamic_engine.py:346-360`
- `kicad_agent/agents/dynamic_engine.py:535`

Required correction:

- Persist every created agent definition in an in-run agent registry.
- Give each assignment a stable ID independent of display name.
- Store report status: `active`, `superseded`, `rejected`, or `resolved`.
- Feed validators only active reports from the current assignment generation.

### 3.4 P0: Unsupported findings remain in the final report path

The report generator reads raw latest agent reports, strategic output, and certification output. Rejected or hallucinated claims are not reliably quarantined before report generation.

Examples from fresh reports:

- `ESP32-PoE_Rev_M1` recommends adding impedance-matching resistors to series AC-coupling capacitors even though the specialist prompt explicitly warns against inventing this fix.
- `ESP32-PoE_Rev_M1` recommends connecting `U5` pin 7 to ground without verified pin-function evidence.
- `ruuvitag_revb71` recommends tying unused GPIO pins to a known state although the parser does not prove the pin semantics.

These may be reasonable questions for an engineer. They are not verified report findings.

Relevant code:

- `kicad_agent/reporting/generator.py:54-64`
- `kicad_agent/reporting/generator.py:118-148`
- `kicad_agent/reporting/generator.py:196-214`

Required correction:

- Build the final report from an approved finding ledger, not from raw agent prose.
- Split output into `verified findings`, `engineering hypotheses`, and `human-review questions`.
- Never publish an action item as verified when required evidence is unavailable.

### 3.5 P1: Conflict candidates are generated too broadly

The conflict candidate builder treats recommendations that share a target as potential contradictions. Compatible or identical recommendations can therefore become conflict candidates. Historical conflicts are then fed back into later prompts.

Fresh `hackrf-one` evidence:

| Iteration | Candidate count | Approximate candidate characters |
| ---: | ---: | ---: |
| 1 | 1 | small |
| 2 | 3 | small |
| 3 | 138 | 38,500 |
| 4 | 138 | 38,500 |
| 5 | 138 | 38,500 |

Examples of false conflict pressure:

- Multiple agents recommending decoupling on `VCC`.
- One agent recommending regulator verification and another recommending regulator improvement.
- One agent recommending a pull-up or pull-down and another recommending a known-state check.

Relevant code:

- `kicad_agent/agents/strategic_engineer.py:101-130`
- `kicad_agent/agents/strategic_engineer.py:216-266`

Required correction:

- Normalize recommendations into typed actions.
- Deduplicate identical actions.
- Coalesce compatible actions.
- Generate a conflict candidate only when actions are structurally incompatible.
- Do not carry unverified conflict prose forward as state.

### 3.6 P1: Hallucination records include duplicates and schema failures

Agent findings currently use a free-text `component_or_net` string. Recommendations similarly use a free-text target string. Models return values such as:

- multiple references in one field
- prose suffixes such as `VCC rail`
- partial values such as `Pin 7`
- formatting fragments such as `Net-(C104-Pad2))`

The checker splits strings using regular expressions and then checks existence. This mixes two different problems:

1. The model returned malformed structured output.
2. The model cited a valid-looking reference that is not on the board.

Fresh final hallucination summaries:

| Board | Total | Unique | Duplicate records |
| --- | ---: | ---: | ---: |
| ESP32-PoE_Rev_M | 4 | 3 | 1 |
| ESP32-PoE_Rev_M1 | 8 | 4 | 4 |
| hackrf-one | 44 | 25 | 19 |
| marzipan | 48 | 27 | 21 |
| ruuvitag_revb71 | 0 | 0 | 0 |
| ruuvitag_revb8 | 0 | 0 | 0 |

Relevant code:

- `kicad_agent/core/schemas.py:40-48`
- `kicad_agent/agents/validators/hallucination.py:81-84`
- `kicad_agent/agents/strategic_engineer.py:705-716`

Required correction:

- Replace free-text targets with typed lists:

```json
{
  "targets": [
    {"kind": "component", "ref": "U5"},
    {"kind": "pin", "ref": "U5", "pin": "7"}
  ]
}
```

- Reject malformed output before it enters memory.
- Retry with validation feedback when practical.
- Deduplicate findings using stable assertion IDs.
- Report malformed output separately from unsupported references.

## 4. Memory-Layer Audit

The project has three different forms of memory. They should not be conflated.

### 4.1 In-run workflow state

The dynamic engine stores the latest report for each agent in `memory["all_agent_results"]`. Validators receive that aggregate state on later iterations.

What works:

- Later iterations can see earlier agent work.
- Rerun decisions can use validator feedback.

What fails:

- Rejected, superseded, and resolved reports are not cleanly separated.
- Focused reports can remain active after their generating assignment is stale.
- Validators repeatedly see stale findings.
- The final report generator can still consume stale raw prose.

Required correction:

- Use an explicit state model:

```text
Assignment -> Report -> Finding -> Evidence -> Review status
```

- Mark old reports `superseded` when an assignment reruns.
- Mark unsupported findings `rejected`.
- Pass only active and validated findings to later agents.

### 4.2 `MemoryLayer` issue lifecycle

`MemoryLayer` stores lifecycle information keyed only by reference. Its `get_persisting_issues(agent_name)` method ignores `agent_name` while iterating the lifecycle map. It also does not resolve an issue when a later report is clean.

A direct semantic probe reproduced the defect:

1. `power_agent` reports an issue on `U1` in iterations 1 and 2.
2. `rf_agent` reports an issue on `T1` in iterations 1 and 2.
3. `power_agent` reports clean status in iteration 3.
4. Querying persisting issues for either agent returns both `U1` and `T1`.
5. Building context for `power_agent` still injects unrelated `T1` and resolved `U1` as persisting concerns.

Relevant code:

- `kicad_agent/core/memory.py:17`
- `kicad_agent/core/memory.py:53-78`
- `kicad_agent/core/memory.py:86-96`
- `kicad_agent/core/memory.py:100-154`

Required correction:

- Key lifecycle entries by stable finding ID, assignment ID, and target.
- Track `first_seen_iteration`, `last_seen_iteration`, `status`, and `resolved_iteration`.
- Filter retrieval by requesting agent or declared domain where appropriate.
- Resolve absent findings after a successful reassessment.
- Never convert old concerns into current facts without revalidation.

### 4.3 Disk snapshots

The CLI snapshots strategic output, certification output, and the reports directory. It does not persist a normalized workflow-state snapshot.

What works:

- Some audit artifacts survive each iteration.

What fails:

- The entire reports directory is copied repeatedly, including stale files.
- Memory state is not directly inspectable after a run.
- Resume and forensic debugging are weak.

Relevant code:

- `kicad_agent/cli.py:43-64`
- `kicad_agent/cli.py:249-254`

Required correction:

- Write a sanitized `analysis_state.json` for every iteration.
- Persist agent registry, assignments, active reports, approved findings, rejected findings, evidence IDs, and convergence blockers.
- Snapshot only changed report artifacts or use immutable per-iteration artifact paths.
- Do not persist hidden chain-of-thought.

### 4.4 Cross-run contamination

No evidence was found that deleted historical runs contaminate a newly started analysis. A new CLI execution starts new state. The current defects are within-run lifecycle and stale-state defects.

## 5. Context Size and Hallucination Risk

The concern about giving agents too much content is correct. The current workflow often sends substantially more context than needed.

Measured specialist context sizes from fresh runs:

| Board | Representative specialist contexts |
| --- | --- |
| ESP32-PoE_Rev_M | 76,765 to 122,789 characters |
| ESP32-PoE_Rev_M1 | 76,781 to 123,628 characters |
| hackrf-one | 91,013 to 150,038 characters |
| marzipan | 150,038 characters for all three initial agents |
| ruuvitag_revb71 | 19,927 to 41,869 characters |
| ruuvitag_revb8 | 49,092 to 54,014 characters |

Some contexts hit truncation limits. Truncating raw serialized text can also create invalid or misleading partial JSON.

The main causes:

- Full net maps are added even after component pruning.
- Some specialist domains are too broad.
- Planner-requested chunks are free-form strings.
- Unsupported chunks are silently ignored.
- Large validation history is appended repeatedly.
- Conflict candidates can grow without a practical bound.

Fresh examples:

- `hackrf-one` requested unsupported chunks such as `ic_u1` through `ic_u25`. The extractor understands `component_...`, not `ic_...`, so those chunks were ignored.
- `ruuvitag_revb8` requested missing `component_P7`.
- The Ruuvi boards kept roughly 92 to 94 percent of components in some specialist contexts, which is not meaningful slicing.

Relevant code:

- `kicad_agent/agents/dynamic_engine.py:131-204`
- `kicad_agent/core/schemas.py:17`
- `kicad_agent/agents/strategic_engineer.py:216-234`

Required correction:

- Make context requests typed enums or validated discriminated objects.
- Resolve requested chunks before execution and fail visibly on unknown chunks.
- Send only assigned components, directly connected nets, required local neighbors, and a bounded evidence index.
- Summarize history into typed state changes.
- Use budget checks before prompt construction.
- Never truncate a serialized object in the middle; prune the source object first.

## 6. Deterministic Code Versus LLM Judgment

The correct architecture needs both. The current problem is not that deterministic Python exists. The problem is that responsibilities are mixed.

### Deterministic Python should own

- KiCad parsing and canonical identifiers
- graph construction
- source-backed facts
- scope assignment
- reference validation
- schema validation
- deduplication
- iteration counters
- active versus stale report state
- convergence conditions
- certification gates
- output filtering
- audit logs

### The LLM should own

- bounded interpretation of validated evidence
- explanation of risk
- hypothesis generation
- prioritization
- concise human-review questions
- engineering suggestions clearly labeled as suggestions

### The LLM should not own

- whether a component exists
- whether an assignment was completed
- whether a conflict list is empty
- whether a finding is approved
- whether the workflow converged
- invented pin semantics
- invented PCB placement, impedance, or routing claims when those data are unavailable

The pipeline should not attempt to make Python parse creative prose into critical control state. Use Pydantic models with semantic validators and reject invalid output.

## 7. Responsibility Prompting

Adding a sense of responsibility is useful, but it must be professional and operational. Emotional pressure does not improve correctness. Phrases such as "legendary" or "my job depends on it" should be removed.

Use explicit epistemic rules:

```text
You are responsible for producing an evidence-bounded engineering review.

For every claim:
1. Cite the exact evidence IDs that support it.
2. Distinguish verified fact, hypothesis, and human-review question.
3. Abstain when the supplied evidence cannot prove the claim.
4. Never infer pin function, placement, routing quality, signal integrity, or component role unless the required evidence is present.
5. Never invent a component, net, pin, or source-backed property.
6. Return only the assigned scope.
7. If evidence conflicts, report the uncertainty instead of choosing a convenient answer.
```

This must be enforced by code. A prompt is a behavioral instruction, not a correctness boundary.

Also remove requests for hidden chain-of-thought. Store concise fields such as:

- `evidence_summary`
- `assumptions`
- `uncertainties`
- `human_review_required`

Relevant code:

- `kicad_agent/core/schemas.py:55`
- `kicad_agent/agents/dynamic_engine.py:402-434`
- `kicad_agent/agents/planner.py:49`
- `kicad_agent/agents/validators/certification.py:91`

## 8. Other Important Findings

### 8.1 Certification is not fail closed

The deterministic hard-rule layer does not block all mandatory revision cases consistently. For example, small non-empty `must_cover` lists can remain eligible for approval because the override is threshold-based.

Relevant code:

- `kicad_agent/agents/validators/pipeline.py:121-136`

Required correction:

- Block approval on any active mandatory coverage item.
- Block approval on any unresolved validated conflict.
- Block approval on any malformed critical output.
- Block approval on any rejected finding that still appears in a publishable section.

### 8.2 Deterministic prescan is merged too late

Prescan findings are written and later merged into the report, but they are not consistently part of the same validation and certification path.

Relevant code:

- `kicad_agent/cli.py:368-374`
- `kicad_agent/reporting/generator.py:118-148`

Required correction:

- Convert prescan results into candidate findings before specialist review.
- Validate them using the same evidence ledger.
- Publish them only after review classification.

### 8.3 Prescan rules can overclaim

Examples:

- A single-pad net is always treated as a finding except for a broad string-based skip.
- Any net containing `"nc"` can be skipped.
- Decoupling checks do not prove local physical proximity.
- Generic `U*` unconnected-pad recommendations can imply pin semantics that the parser has not established.

Relevant code:

- `kicad_agent/core/prescan.py:55-57`
- `kicad_agent/core/prescan.py:108-115`
- `kicad_agent/core/prescan.py:124-136`

Required correction:

- Label these as candidates or questions unless the required schematic and layout evidence is available.
- Use exact net classification rather than substring heuristics.

### 8.4 Token accounting is broken

All six fresh runs report zero tokens while agent events clearly occurred.

Relevant code:

- `kicad_agent/agents/dynamic_engine.py:468-477`
- `kicad_agent/core/tracer.py:24-25`
- `kicad_agent/core/tracer.py:54-55`
- `kicad_agent/core/tracer.py:78-80`

Required correction:

- Adapt accounting to the actual Crew/model response object.
- Add a regression test with a fake response containing known usage.
- If usage is unavailable, record `unknown`, not zero.

### 8.5 Debug logs are oversized and can contain prompt content

Fresh log sizes:

| Board | Log bytes |
| --- | ---: |
| ESP32-PoE_Rev_M | 5,060,810 |
| ESP32-PoE_Rev_M1 | 3,692,836 |
| hackrf-one | 9,127,544 |
| marzipan | 12,355,823 |
| ruuvitag_revb71 | 1,638,369 |
| ruuvitag_revb8 | 1,784,428 |

Debug logging is enabled by default and third-party client logs can include large request content.

Relevant code:

- `kicad_agent/config.py:20`
- `kicad_agent/cli.py:306`
- `kicad_agent/utils/logging.py`

Required correction:

- Disable debug logs by default.
- Silence or sanitize model-client and HTTP logs.
- Log prompt hashes, lengths, assignment IDs, and evidence IDs by default.
- Make sanitized prompt capture an explicit diagnostic option.

### 8.6 Layout-analysis capability is overstated

The PCB parser does collect component locations, track segments, and vias. However, stored pad data contain pad numbers and net assignments without pad geometry. The connectivity guard then evaluates logical reachability from net membership with optional passive bridging. It does not prove copper continuity or physical layout quality.

The current workflow cannot verify:

- actual copper continuity from pad geometry through segments, vias, and zones
- clearance or design-rule compliance
- differential-pair matching
- impedance
- current density
- thermal performance
- physical decoupling distance

Relevant code:

- `kicad_agent/agents/parser.py:101-116`
- `kicad_agent/agents/parser.py:133-169`
- `kicad_agent/agents/validators/hallucination.py:121-192`
- `kicad_agent/agents/validators/hallucination.py:229-258`

Required correction:

- Rename the existing guard to a logical net-membership or logical-reachability guard.
- Parse and connect the required geometry before claiming physical-route verification.
- Import KiCad CLI DRC output where available.
- Report unsupported physical checks explicitly instead of implying that they passed.

### 8.7 Completeness filtering can hide important parts

The completeness checker automatically skips broad passive categories. The hard-rule layer also strips `must_cover` references by prefix, including `J`. That can hide an important connector, matching-network part, feedback part, shunt, or filter component.

Connector classification is also vulnerable to incomplete context: the completeness checker reads `ctx.component_nets`, which is a filtered connectivity map rather than the full deterministic map.

Relevant code:

- `kicad_agent/agents/validators/completeness.py:14-24`
- `kicad_agent/agents/validators/completeness.py:73-106`
- `kicad_agent/agents/validators/pipeline.py:105-121`
- `kicad_agent/agents/strategic_engineer.py:621-650`

Required correction:

- Use the full deterministic component-to-net map for completeness decisions.
- Classify by verified type and circuit role, not by reference prefix alone.
- Group passives into bounded circuit blocks instead of skipping them globally.
- Do not strip a mandatory coverage item after classification without an auditable reason.

### 8.8 The installed CLI package is incomplete

A current `uv build` check produced a wheel containing only:

```text
kicad_agent/cli.py
kicad_agent/config.py
```

The CLI imports modules from `agents`, `core`, `reporting`, and `utils`, so the installed command will fail outside the source checkout.

Cause:

- `pyproject.toml` declares only `packages = ["kicad_agent"]`.

Required correction:

- Add package discovery for all runtime subpackages.
- Ensure required package markers are present.
- Add a clean-wheel installation and CLI smoke test.

### 8.9 Provider configuration and project documentation are misleading

`config.py` always maps `OPENAI_API_BASE` and `OPENAI_API_KEY` to NVIDIA variables, regardless of the selected model provider. The documentation also claims small sliced prompts, physical-route accuracy, a root `main.py` entry point, and complete critical-logic test coverage. Those claims do not match the current implementation or fresh measurements.

Relevant code and documentation:

- `kicad_agent/config.py:11-16`
- `README.md:34-40`
- `README.md:75-88`
- `README.md:105`

Required correction:

- Configure credentials conditionally from the selected provider.
- Validate required variables at startup.
- Update documentation from measured benchmark output after the implementation fixes.

## 9. Recommended CLI Workflow

The CLI should use a staged, typed workflow:

```text
1. Parse KiCad sources
2. Build canonical board graph and evidence index
3. Run deterministic candidate detectors
4. Plan bounded specialist assignments
5. Validate requested context chunks
6. Build small evidence packets per assignment
7. Run specialists with typed output
8. Validate schema, references, evidence, and assignment coverage
9. Retry malformed output or quarantine it
10. Normalize and deduplicate findings
11. Detect typed action conflicts
12. Create focused assignments only for real coverage gaps
13. Rerun using a persistent assignment registry
14. Evaluate deterministic convergence gates
15. Generate Markdown from the approved ledger
16. Save a sanitized per-iteration state snapshot
```

Recommended report structure:

```text
Executive summary
Verified findings
Engineering hypotheses requiring review
Questions blocked by missing evidence
Verified clean scope
Unreviewed or unable-to-assess scope
Audit metadata
```

## 10. Remediation Order

### P0: Make convergence and publication trustworthy

1. Normalize certification and conflict models.
2. Move status and convergence decisions into deterministic Python.
3. Add an assignment registry and correct focused-agent reruns.
4. Replace raw-report publication with an approved finding ledger.
5. Add strict typed target and evidence schemas.
6. Quarantine malformed and unsupported LLM output.
7. Correct coverage semantics with deterministic assigned scope and per-ref verdicts.
8. Stop prefix-based removal of mandatory coverage items.

### P1: Reduce hallucination pressure and runtime cost

1. Fix memory lifecycle isolation and resolution.
2. Replace broad conflict collision logic with normalized typed actions.
3. Bound history and conflict context.
4. Validate planner chunk requests.
5. Build smaller evidence packets.
6. Fix token accounting.
7. Reduce and sanitize logging.

### P2: Strengthen engineering quality

1. Reclassify uncertain prescan rules as candidates.
2. Persist sanitized workflow-state snapshots.
3. Add CLI summary metrics for active, rejected, resolved, and blocked findings.
4. Add explicit human-review markers for unavailable evidence.
5. Configure test discovery so sample repositories do not pollute the project test run.
6. Fix package discovery and add an installed-CLI smoke test.
7. Correct provider configuration and refresh misleading documentation.
8. Add geometry-aware analysis or clearly label unsupported physical checks.

## 11. Required Regression Tests

Before trusting reports, add tests for:

1. Empty nested conflict report permits convergence.
2. One real conflict blocks convergence.
3. A focused agent can run, rerun, and supersede its old report.
4. A clean rerun resolves a prior lifecycle finding.
5. Agent A does not receive Agent B's unrelated persisting issue.
6. Unsupported references are rejected before entering memory.
7. Combined or malformed target strings cannot enter the finding ledger.
8. Coverage is based on assigned references and typed verdicts.
9. Unknown context chunks fail visibly.
10. Compatible recommendations do not become conflict candidates.
11. Duplicate findings collapse to one stable assertion.
12. Report generation cannot publish rejected findings.
13. Any non-empty mandatory coverage list blocks approval.
14. Token usage is recorded or explicitly marked unknown.
15. Prompt construction stays within a configured evidence budget.
16. Important connectors and passives cannot disappear through prefix-based filtering.
17. The built wheel imports every runtime module and starts the installed CLI.
18. Logical connectivity output is never labeled physical-route verification.

Current focused test result:

```text
103 passed
```

The new first-pass regressions cover F1 through F5. The remaining tests listed above are still required. Running `pytest` at the repository root can also collect tests from sample repositories unless discovery is constrained.

## 12. Bottom Line

The fresh runs confirm that the main issue is workflow integrity, not merely prompt quality. The project currently allows LLM prose to influence critical state without enough normalization, lets stale reports remain influential, overloads some prompts, and can never satisfy its own no-conflict check because of a data-shape mismatch.

The correct next implementation pass is to make the CLI evidence-led and fail closed. Once the P0 items are fixed, rerun the same six boards and compare:

- convergence reason per iteration
- active versus stale findings
- validated versus rejected assertions
- context size per assignment
- conflict count after normalization
- focused assignment lifecycle
- real token usage
- final report claims against approved evidence
