# Codex Re-Audit - Current Project State

Date: 2026-06-03

Scope:
- Codebase under `D:\Bangalore Internship\KiCAD_Agent_analysis`
- Fresh run artifacts in `runs/`
- Historical artifacts in `runs_old/` were not used for judging current behavior

Verification performed:
- `uv run pytest tests -q` -> `110 passed, 1 warning`
- `uv run python -m compileall kicad_agent main.py tests` -> passed
- `uv run python main.py --help` -> passed

The warning during test execution is from `.pytest_cache` access permissions. The CLI also emits a LiteLLM model-cost-map network warning in this sandbox, then falls back to local data. Neither blocks local execution.

## Executive Diagnosis

The project is better than the previous state: packaging is fixed, `main.py` exists, report generation is mostly deterministic, debug mode defaults are safer, and the memory layer is more scoped than before.

The main remaining problem is not a single prompt issue. The workflow still mixes three different meanings into one final status:

1. The board has verified design findings.
2. The agents failed, hallucinated, or exceeded provider limits.
3. The workflow did not finish coverage/certification.

Because all three are represented as `needs_revision`, the pipeline keeps iterating even when more iterations cannot solve the actual condition. This is why small and large boards both hit the maximum iteration count.

## Current Run Results

### `ESP32-PoE_Rev_E/33a60763ffde`

Final status: `needs_revision`

Final blockers:
- `hallucinations`
- `accepted_findings_require_revision`

Iteration pattern:
- Iteration 1 had missing coverage and hallucinations.
- Iterations 2-5 had no missing coverage, but repeated hallucination blockers and accepted medium findings remained.

Main evidence:
- The checker repeatedly rejects claims involving U4 and `+3V3`; the board evidence says U4 is connected to `+3.3VLAN`.
- Accepted findings remain, including potential ESD/decoupling/GPIO/power-drop issues.

Interpretation:
- The workflow is fail-closed because accepted medium findings automatically block approval.
- The hallucination gate has no resolution path after the repeated offending agents are skipped/quarantined.
- Some power-net hallucinations may be strict canonical-net-name issues, not necessarily semantic design errors.

### `hackrf-one/ecef2ab542ce`

Final status: `needs_revision`

Final blockers:
- `hallucinations`
- `uncoverable_components`
- `accepted_findings_require_revision`

Iteration pattern:
- Early iterations had missing coverage and certification/provider failures.
- By iteration 5, missing coverage was gone, but hallucinations, sticky uncoverable components, and accepted findings remained.

Main evidence:
- `U4` and `R6` became `uncoverable_components`.
- U13 claims from `ic_specialist_agent` were rejected because the real U13 nets were only `GND`, `Net-(C50-Pad1)`, and `Net-(C58-Pad2)`, not `/frontend/RX_AMP_OUT`.
- Many accepted focused-agent findings are weak claims like "potential electrical risk due to lack of information".
- The run expanded to 33 registered agents and hit several 429 rate-limit failures.

Interpretation:
- Focused-agent expansion creates too many LLM calls.
- LLM-generated "uncoverable" decisions are too powerful and become sticky.
- The accepted ledger is admitting weak/unverified findings because it mostly checks for absence of hallucination, not strong evidence.

### `ruuvitag_revb8/3d819dad6a5f`

Final status: `needs_revision`

Final blockers:
- `failed_agents`
- `certification_error`
- `accepted_findings_require_revision`

Iteration pattern:
- Missing coverage was gone by iteration 3.
- `sensor_interface_agent` kept failing because it requested unresolved component `P7`.
- Final certification failed with a LiteLLM 429 rate-limit error.

Main evidence:
- `P7` does not resolve as a component chunk.
- The invalid context request is caught only when the agent executes, so it repeats across iterations.
- The final certification step still depends on an LLM call, so provider failure becomes a final board blocker.

Interpretation:
- Planner manifests need validation before execution.
- Certification should not be an LLM control gate.

## Why All Boards Still Hit Max Iterations

The immediate reason is the final gate in the pipeline:

- Accepted `medium` and `high` findings add `accepted_findings_require_revision`.
- Hallucinated findings add `hallucinations`.
- Failed agents add `failed_agents`.
- Uncoverable components add `uncoverable_components`.
- Certification provider errors add `certification_error`.

This is conservative, but it causes a workflow problem: the engine treats persistent findings, provider failures, invalid planner output, and real board issues as if they can all be solved by "one more iteration".

They cannot.

The pipeline should stop iterating when the remaining blockers are not retry-actionable. For example:

- Accepted verified design findings should end as `analysis_complete_with_findings` or `needs_design_revision`, not trigger more agent retries.
- Provider failures should end as `incomplete_provider_error`.
- Invalid planner output should be repaired before execution, not rediscovered for five iterations.
- Hallucinated agents should be quarantined and their findings removed from the active ledger; if no active unsupported claims remain, hallucination history should not permanently block the board.

## Code Findings

### P0 - LLM certification still controls final status

File: `kicad_agent/certification.py`

The certification stage still builds a CrewAI agent and calls an LLM. In the Ruuvi run, this failed with a 429 and caused final blocker `certification_error`.

This should be deterministic. The pipeline already has structured validation data, accepted/rejected findings, coverage, failed agents, and blocker lists. Use those to build the certification result directly. If an LLM narrative is wanted, keep it optional and never allow it to change status.

Fix:
- Replace control-path LLM certification with deterministic status synthesis.
- Keep optional LLM prose generation outside the gate.
- Treat provider failure in optional prose as a report-note, not a board failure.

Verification:
- Run Ruuvi again and confirm no final `certification_error` appears from LiteLLM 429.
- Unit-test certification with accepted findings, failed agents, hallucinations, and clean validation input.

### P0 - Planner manifest validation happens too late

Files:
- `kicad_agent/dynamic_engine.py`
- `kicad_agent/strategic_engineer.py`
- `kicad_agent/cli.py`

The Ruuvi run repeatedly failed `sensor_interface_agent` with `Unresolved component chunk requested: P7`. This should not reach agent execution.

Fix:
- Validate every manifest immediately after planning and replanning.
- Validate each `context_requests` entry against the available component refs, net names, and supported domains.
- If a request is invalid, send a repair instruction to the planner or remove the invalid request before execution.
- Unknown domains must fail validation explicitly instead of being silently ignored.

Verification:
- Add a test manifest containing nonexistent `P7`; assert the system repairs or rejects it before `DynamicAgentEngine.run_agent`.
- Re-run Ruuvi and confirm `sensor_interface_agent` does not fail on `P7`.

### P0 - Focused agents still use the old manifest schema

File: `kicad_agent/cli.py`

Focused agents are created with `required_context_chunks`, but the dynamic engine now reads `context_requests`. That makes focused agents run with empty or wrong context.

Observed effect:
- HackRF focused agents logged heavy pruning and weak findings.
- Several focused agents produced "lack of information" style accepted findings.

Fix:
- Replace focused-agent `required_context_chunks` with `context_requests`.
- Include the focused component and its local nets using the current schema.
- Add a regression test that constructs a focused agent and asserts it receives the target component context.

Verification:
- Re-run HackRF and inspect the focused-agent prompt metadata.
- Confirm focused agents include the requested component and do not run with empty target context.

### P0 - Manifest scope loading still reads the old schema

File: `kicad_agent/strategic_engineer.py`

`_load_manifest_scope()` still reads `required_context_chunks`. Current manifests use `context_requests`. This breaks owner mapping for `must_cover` components and weakens targeted replanning.

Fix:
- Read `context_requests` first.
- Keep fallback support for `required_context_chunks` only for old artifacts/tests.
- Add a unit test with current-schema context requests.

Verification:
- Confirm `must_cover` owner lookup maps uncovered refs to the intended agents.
- Re-run a board with missing coverage and confirm the replanner targets the correct owner agents.

### P0 - Must-cover history uses stale result fields

File: `kicad_agent/cli.py`

The must-cover history logic checks `components_analyzed`, but current results are structured around `per_ref_verdicts`. This means attempted-agent tracking is incomplete or wrong.

Fix:
- Derive covered/analyzed refs from `per_ref_verdicts`.
- Keep a fallback for `components_analyzed` if needed.
- Populate `prior_results` in validator feedback history or update stuck detection to read the current fields.

Verification:
- Add a test where an agent covers a ref through `per_ref_verdicts`; assert it is counted as attempted.
- Confirm stuck detection and reassignment can actually trigger.

### P1 - Accepted findings are not evidence-strict enough

Files:
- `kicad_agent/pipeline.py`
- `kicad_agent/reporting/generator.py`
- validation/certification components

The accepted ledger includes claims that are not necessarily verified design defects. Examples from HackRF include many "potential electrical risk due to lack of information" focused findings.

Fix:
- Split findings into states:
  - `verified`
  - `hypothesis`
  - `needs_human_review`
  - `unsupported`
  - `rejected`
- Require exact evidence anchors for `verified`.
- Do not let weak hypothesis findings block approval as `accepted_findings_require_revision`.
- Report hypotheses separately as review notes.

Verification:
- Re-run HackRF and confirm weak "lack of information" findings are not counted as accepted board defects.
- Confirm the report separates verified design issues from manual-review items.

### P1 - The workflow lacks retry-actionability logic

File: `kicad_agent/pipeline.py`

The engine keeps iterating while blockers remain, but not all blockers can be solved by another iteration.

Fix:
- Classify blockers as retry-actionable or terminal.
- Retry-actionable examples: missing coverage with a valid owner, resolvable conflict, repairable manifest error.
- Terminal examples: verified design finding, provider limit exhausted, human-review-only finding, component truly missing from available design evidence.
- Stop early when only terminal blockers remain.

Verification:
- Re-run ESP32 and confirm it stops before max iterations once coverage is complete and only accepted findings remain.
- Final status should clearly distinguish "analysis complete with findings" from "workflow incomplete".

### P1 - Context packets are still too large

File: `kicad_agent/dynamic_engine.py`

Fresh logs show many agents still receive almost the whole board:

- ESP32 agents prune 129 components to about 118.
- HackRF agents prune 437 components to about 412.
- Ruuvi agents prune 66 components to about 61-62.

This contradicts the intended focused-agent architecture and increases hallucination/rate-limit risk.

Fix:
- Build compact evidence packets per assignment:
  - target refs
  - direct nets
  - one-hop related components
  - selected power rails
  - validator-required snippets
- Avoid sending broad component inventory unless the agent is explicitly a board-level reviewer.
- Enforce a hard per-agent context budget by token estimate, not only character count.

Verification:
- Re-run all boards and confirm large-board prompts are materially smaller.
- Confirm prompt logs no longer show 90%+ of board components being sent to most agents.

### P1 - Unknown context domains are silently ignored

File: `kicad_agent/dynamic_engine.py`

The HackRF manifest requested `domain: rf_nets`, but the extractor only handles known domains like `components`, `nets`, and `power_nets`. Unknown domains should not silently disappear.

Fix:
- Add explicit validation for allowed domains.
- Fail fast with a planner-repair error for unknown domains.
- Consider defining domain aliases like `rf_nets` only if they are backed by deterministic extractors.

Verification:
- Add a test where a manifest requests `rf_nets`; assert either deterministic resolution or validation failure before execution.

### P1 - Token accounting is still misleading

Files:
- `kicad_agent/tracing.py`
- `kicad_agent/dynamic_engine.py`

Fresh run summaries report all token totals as `0`. That is not credible for non-empty LLM runs.

Fix:
- Robustly extract usage from CrewAI/LiteLLM response objects.
- If usage is missing, record `unknown`, not `0`.
- If usage reports zero for a non-empty prompt, treat it as unknown and include provider/model metadata.

Verification:
- Run one agent call and inspect `run_trace.json`; token fields should be real numbers or `unknown`, not false zeroes.

### P1 - Rate-limit handling is not workflow-aware

Files:
- `kicad_agent/cli.py`
- `kicad_agent/dynamic_engine.py`
- `kicad_agent/config.py`

HackRF and Ruuvi hit multiple 429 failures. HackRF expanded to 33 registered agents, which is too many for a provider-limited workflow.

Fix:
- Add global retry/backoff for 429.
- Lower concurrency dynamically after provider errors.
- Cap focused-agent creation per iteration.
- Do not run LLM certification after many agent calls.

Verification:
- Re-run HackRF and Ruuvi under the same provider limits.
- Confirm 429s are retried/backed off and provider failures are reported separately from board design revision.

### P1 - Hallucination handling has no clean recovery path

Files:
- `kicad_agent/pipeline.py`
- validation components

The system can skip/quarantine agents after repeated hallucinations, but the final blocker can remain `hallucinations`. This means old hallucination history can block the board even after the offending claims are removed from active findings.

Fix:
- Track active unsupported claims separately from historical rejected hallucinations.
- Use historical hallucinations to reduce trust and reassign work.
- Do not let historical rejected claims block final status after active findings have been removed or superseded.

Verification:
- Re-run ESP32 and confirm rejected U4/+3V3 claims do not permanently block if no active accepted claim depends on them.

### P2 - Documentation still overclaims

File: `README.md`

The README still describes capabilities more strongly than the current implementation proves, including small prompt sizes and route-level mathematical accuracy. Current logs show much larger prompts and logical netlist checks, not physical-route proof.

Fix:
- Update README claims to match current behavior.
- Separate implemented features from planned features.
- Avoid "100%" claims unless backed by tests and run evidence.

Verification:
- Compare README claims against current logs and tests.

## Memory Layer Assessment

The memory layer is improved. It now keys memories by agent/ref style identifiers and filters by scope, which is much safer than global memory injection.

Remaining issues:
- Memory should not preserve weak hypotheses as if they were verified facts.
- Memory should store finding state and evidence anchors.
- Memory should distinguish active findings from rejected/superseded findings.
- Memory should not let LLM-decided `uncoverable_components` become sticky without deterministic support.

Fix:
- Store structured records with `state`, `evidence_refs`, `source_agent`, `iteration`, and `superseded_by`.
- Retrieve only memories matching the current assignment refs and compatible finding states.
- Never inject rejected hallucinations as useful facts; inject them only as warnings.

Verification:
- Add tests showing that memory retrieval for one component does not leak unrelated component findings.
- Add tests showing rejected findings are not reused as accepted evidence.

## Professional-Grade Gaps

The project is close to a useful CLI analyzer, but not yet professional-grade because:

- It cannot clearly distinguish "board has findings" from "workflow failed".
- It still uses LLM output for control gates where deterministic code should decide.
- It has schema migration inconsistencies between `required_context_chunks` and `context_requests`.
- It sends too much board context to many agents.
- It accepts weak claims too easily.
- Provider failures become board-quality failures.
- Token/cost reporting is currently unreliable.
- Some documentation claims exceed current evidence.

## Recommended Fix Order

1. Remove LLM certification from the control path.
2. Validate and repair manifests before any agent execution.
3. Finish the schema migration to `context_requests` everywhere.
4. Add retry-actionability logic so the workflow stops when more iterations cannot help.
5. Make accepted findings evidence-strict and split verified findings from hypotheses.
6. Shrink context packets around target refs and local evidence.
7. Add provider-aware rate limiting and backoff.
8. Fix token accounting.
9. Update README claims.

This order is chosen because items 1-4 directly explain the repeated max-iteration `needs_revision` behavior. Items 5-9 improve correctness, cost, and professional quality after the workflow can terminate cleanly.
