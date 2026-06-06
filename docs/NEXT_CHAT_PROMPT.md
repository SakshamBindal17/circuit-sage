# Next Chat Session — Start Here

## What This Is

KiCad PCB multi-agent analysis system (Python, CrewAI framework).
Planning is complete — 4 rounds of expert architectural review done.
Your job: implement the finalized plan.

## Step 1 — Read These Files in Exact Order

Read ALL of these before doing anything else:

1. `EXPERT_REVIEW_BRIEF.md`     — full current architecture description (what exists today)
2. `IMPLEMENTATION_PLAN.md`     — complete finalized plan (4 rounds of review, all bugs fixed)
3. `validator_agent.py`         — main file being completely rewritten
4. `strategic_engineer.py`      — being modified (ValidatorContextBuilder + split decide_rerun)
5. `main.py`                    — being modified (run IDs, snapshots, must_cover_history)
6. `memory_layer.py`            — being modified (thread safety, persistence key, auto-escalation)
7. `dynamic_agent_engine.py`    — being modified (components_analyzed validation + prompt)
8. `parser_agent.py`            — being modified (parser_metadata + confidence checks)
9. `utils.py`                   — being modified (atomic_write_json)
10. `report_generator.py`       — read only (understand interface — NOT being changed except
                                  one prompt addition for approved_no_findings)

## Step 2 — Confirm Understanding

After reading, confirm you understand:
- Current architecture and what each file does
- Core problem: `ValidatorAgent.run()` sends one massive prompt (~40,000 tokens) doing
  5 audit tasks simultaneously, causing hallucinations from context overload
- Solution: decompose into `HallucinationChecker` + `CompletenessChecker` (parallel) +
  `CertificationAgent` (serial) — each gets only the minimal data it needs
- `ValidatorContextBuilder` (new class in `strategic_engineer.py`) does all deterministic
  pre-processing before any micro-validator LLM call
- All 13 changes and their correct dependency order (see plan's implementation order graph)

## Step 3 — Implement ONE Change at a Time

Implement in EXACTLY the order listed in `IMPLEMENTATION_PLAN.md`:

```
Change 1:  parser_agent.py       ← start here
Change 2:  main.py infrastructure
Change 3:  tracer.py (new file)
Change 4:  memory_layer.py
Change 5:  dynamic_agent_engine.py
Change 6:  strategic_engineer.py Part A
Change 7:  strategic_engineer.py Part B + ValidatorContextBuilder
Change 8:  validator_agent.py — HallucinationChecker
Change 9:  validator_agent.py — CompletenessChecker
Change 10: validator_agent.py — CertificationAgent
Change 11: validator_agent.py — ValidatorPipeline
Change 12: main.py — per-iteration snapshots
Change 13: tests/ directory
```

For each change:
- Show me the exact code diff / new code
- Wait for my confirmation before proceeding to the next change

## Hard Constraints

- Modify existing files (do NOT create new ones except `tracer.py` and `tests/`)
- `validator_agent.py` is a complete rewrite but keeps the same filename
- `safety_certification.json` output schema must remain IDENTICAL
- `main.py` call site `self.qa_officer.run(strategic_report, memory)` must remain unchanged
- `ValidatorAgent = ValidatorPipeline` alias at bottom of `validator_agent.py` preserves backward compat
- Do NOT touch: `planner_agent.py`, `logger_config.py`
- `report_generator.py` gets ONE addition only: prompt handling for `approved_no_findings` status

## Key Design Decisions Already Made (do not re-debate)

- `ValidatorContextBuilder` is a standalone class in `strategic_engineer.py` (not a method on SE)
- Each micro-validator instantiates its own `LLM()` instance — never share across threads
- `_all_events.append()` in RunTracer happens in writer thread only (not in `log()`)
- `_edit_distance()` is module-level in `validator_agent.py`
- `normalize_net_name()` is module-level in `validator_agent.py` (shared by builder + checker)
- `_count_raw_footprints()` uses indent ≤ 4 guard to avoid double-counting nested occurrences
- `approved_no_findings` checks `strategic_report["aggregated_summary"]` not `memory["all_agent_results"]`
- Persistence key in MemoryLayer is `component_ref` only (no agent name, no issue category)
- `_is_stuck()` fires one iteration behind intentionally (must_cover_history appended after decide_rerun)
- Token budget: warn at 3000 tokens, hard assert at 4000 tokens in CertificationAgent

## If You Get Stuck

The plan is fully specified — every class, method, and code snippet is documented.
If something is ambiguous, the plan's stated reasoning explains the why.
All 4 rounds of reviewer feedback are incorporated; no architectural changes needed.
