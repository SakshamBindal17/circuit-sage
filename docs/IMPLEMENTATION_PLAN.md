# Implementation Plan: KiCad Multi-Agent System Refactor
## Final Version — Post Four-Round Expert Review

---

## Purpose of This Document

This plan covers every change required to fix all issues identified across four rounds
of expert review. All reviewer corrections have been incorporated. This is the version
to implement from — no further audit required unless scope changes.

**Corrections incorporated from Round 3 review:**
1. Parser Check 1 — KiCad has no declared count in header; use raw footprint scan
2. Run ID — use 12-char UUID minimum, not 8-char
3. Tracer — silent writer thread death handled; error handling in `_writer_loop`
4. MemoryLayer persistence key — simplified to `(component_ref)` only; keyword classifier removed
5. SE conflict pre-check — symmetric contradiction detection bug fixed
6. HallucinationChecker — add closest-match to verdicts
7. CompletenessChecker — J* connectors on power nets must not be auto_ok
8. CertificationAgent — merge hallucination lists in Python, not inside LLM
9. ValidatorPipeline — each checker gets its own LLM instance (thread safety)
10. Token guard — warn at 3000, hard assert at 4000
11. Test suite — add symmetric contradiction test; fix test comment
12. Missing: per-iteration snapshots added as Change 13
13. Missing: `_is_stuck()` fully defined in Change 7
14. Missing: `approved_no_findings` handling in ReportGenerator documented in Change 11
15. ValidatorContext — `power_net_names` field added

**Corrections incorporated from Round 4 review:**
1. Parser `_count_raw_footprints()` — indentation guard added; nested `(footprint` inside pad definitions no longer double-counted
2. `approved_no_findings` — checks `strategic_report["aggregated_summary"]` instead of `memory["all_agent_results"]` (current-iteration-only false positive fixed)
3. CompletenessChecker `__init__` — `assert "connector" not in self._CRITICAL_TYPES` added to catch future drift
4. Per-iteration snapshots — `shutil.copytree` gets warning log when source missing + duplicate guard
5. `_is_stuck()` — clarifying comment added: fires one iteration behind by design
6. RunTracer `_all_events` append — moved from `log()` to writer thread to eliminate theoretical race with `write_summary()`
7. `_edit_distance()` — full Levenshtein implementation provided (was referenced but undefined)
8. `_normalize_net()` — extracted to module-level so both `ValidatorContextBuilder` and `CompletenessChecker` share the same function

---

## Guiding Principles

1. Each agent has one narrow responsibility and receives only the context it needs
2. Python handles deterministic logic — LLM handles language understanding only
3. Ground truth (`parsed_board.json`) is the only authority — never an LLM claim
4. Halt loudly on foundation failures — never silently proceed on bad data
5. Lock everything that shared threads touch — performance cost is negligible
6. Enforce architectural constraints in code (Pydantic, asserts) not by convention

---

## Implementation Order and Dependency Graph

```
Change 1:  Parser (foundation — everything depends on ground truth quality)
    ↓
Change 2:  Main.py infrastructure (run IDs, atomic writes, per-iteration snapshots)
    ↓
Change 3:  Tracer / JSONL writer (infrastructure — inject into all LLM calls)
    ↓
Change 4:  MemoryLayer (threading + persistence key fix + remove auto-escalation)
    ↓
Change 5:  DynamicAgentEngine (components_analyzed validation + prompt instruction)
    ↓
Change 6:  StrategicEngineer Part A (strip chain_of_thought + conflict pre-check)
    ↓
Change 7:  StrategicEngineer Part B (ValidatorContextBuilder + split decide_rerun)
    ↓
Change 8:  ValidatorAgent — HallucinationChecker
    ↓
Change 9:  ValidatorAgent — CompletenessChecker
    ↓
Change 10: ValidatorAgent — CertificationAgent
    ↓
Change 11: ValidatorAgent — ValidatorPipeline (orchestrator)
    ↓
Change 12: Test Suite
```

**Why this order:**
- Parser must be correct before any downstream logic is built around its output
- Infrastructure (run IDs, tracer, snapshots) must exist before any agent runs
- MemoryLayer must be thread-safe before parallel agents use it
- Engine validation must exist before SE sees agent outputs
- `ValidatorContextBuilder` (Change 7) must be built and tested before micro-validators
  — micro-validators are coded against the real `ValidatorContext` contract, not a stub
- Micro-validators in dependency order: Hallucination → Completeness → Certification → Pipeline

---

## Change 1 — Parser Agent (`parser_agent.py`)

### What Changes
Add a `parser_metadata` block to `parsed_board.json`. Add 5 sanity checks.
Halt execution in `main.py` if confidence = "low".

### New Output Field
```json
"parser_metadata": {
  "confidence": "high" | "medium" | "low",
  "raw_footprint_count": 47,
  "parsed_component_count": 47,
  "count_match": true,
  "single_pin_nets": ["/NET_A", "/NET_B"],
  "power_net_found": true,
  "power_net_names": ["VCC_3V3", "GND", "VCC_5V"],
  "type_inference_rate": 0.91,
  "unknown_type_components": ["X1", "FL1"],
  "failed_checks": []
}
```

### 5 Sanity Checks (all deterministic Python, no LLM)

**Check 1 — Component count cross-check (CORRECTED):**
KiCad `.kicad_pcb` files do NOT have a declared component count in their header.
There is no `(component_count N)` field to read.

Correct approach: do a fast raw text scan of the file BEFORE full parsing to count
`(footprint ` occurrences (note the trailing space — matches `(footprint "..." ...)` blocks).

**CORRECTED — indentation guard required:** KiCad S-expressions nest `(footprint ...)`
blocks inside pad definitions. A naive `line.count('(footprint ')` counts every
occurrence including nested ones, double-counting multi-pad components. The top-level
`(footprint ...)` block for each component is always at indentation depth 0 or 2 spaces
(indent ≤ 4 characters). Nested occurrences are deeply indented.

```python
def _count_raw_footprints(self, filepath: str) -> int:
    count = 0
    with open(filepath, 'r', encoding='utf-8') as f:
        for line in f:
            stripped = line.lstrip()
            indent   = len(line) - len(stripped)
            if stripped.startswith('(footprint ') and indent <= 4:
                count += 1
    return count
```
Compare `raw_footprint_count` against `len(parsed_data["components"])`.
If difference > 5% → add `"count_mismatch"` to `failed_checks`.

Store `raw_footprint_count` (not "declared_component_count") in `parser_metadata`.

**Check 2 — Single-pin net detection:**
Build `net_connectivity` as today (already done in parser).
Any net with `len(connected_components) < 2` → add to `single_pin_nets`.
If `len(single_pin_nets) > 5` → add `"excess_single_pin_nets"` to `failed_checks`.
A few single-pin nets are normal test points; many suggest a parse failure.

**Check 3 — Dangling component check:**
Any component where ALL pads have `net_name = ""` → fully unconnected.
If more than 10% of components are fully unconnected →
add `"excess_dangling_components"` to `failed_checks`.

**Check 4 — Power net plausibility:**
Check if any net name (case-insensitive, strip leading `/` and `_`) matches:
`vcc`, `vdd`, `3v3`, `5v`, `3.3v`, `gnd`, `ground`, `vbat`, `vmain`
If board has active components (ICs, regulators, MCUs) AND zero power nets found →
add `"no_power_nets_on_active_board"` to `failed_checks`.
Store all matched power net names in `power_net_names` regardless.

**Check 5 — Type inference coverage:**
```python
type_inference_rate = len([c for c in components
                           if c.component_type != "unknown"]) / len(components)
```
If rate < 0.70 → add `"low_type_inference"` to `failed_checks`.
Store rate and `unknown_type_components` list in metadata.

### Confidence Assignment
```python
if len(failed_checks) == 0:
    confidence = "high"
elif failed_checks == ["low_type_inference"]:
    # Type inference alone does not corrupt ground truth connectivity data
    confidence = "medium"
else:
    confidence = "low"
```

### Halt Logic (in `main.py`, immediately after `parser.parse()`)
```python
parser_meta = parser.parsed_data.get("parser_metadata", {})
confidence  = parser_meta.get("confidence", "high")

if confidence == "low":
    logger.error("PARSER CONFIDENCE: LOW")
    logger.error("Failed checks: " + str(parser_meta.get("failed_checks")))
    logger.error("Partial parse saved to: " + parsed_output_file)
    logger.error("Verify the .kicad_pcb file manually before re-running.")
    sys.exit(1)

if confidence == "medium":
    logger.warning("PARSER CONFIDENCE: MEDIUM — " + str(parser_meta.get("failed_checks")))
    logger.warning("Analysis will proceed but agent type-targeting may be imprecise.")
```

### What This Does NOT Change
- Parsing logic itself — only adds metadata and checks on top
- `parsed_board.json` structure — `parser_metadata` is a new top-level key, additive only
- Any downstream file that reads `parsed_board.json`

### Interface to Downstream
`parser_metadata` in `parsed_board.json` and in `parser.parsed_data["parser_metadata"]`.
`main.py` reads confidence at startup. `ValidatorContextBuilder` (Change 7) reads
`power_net_names` and `type_inference_rate` from it.

---

## Change 2 — Main.py Infrastructure (`main.py`)

### What Changes
Run-namespaced output directories. Atomic file writes. `latest_run_id.txt`.

### Run ID Generation (CORRECTED — use 12-char minimum)
8-char UUID has ~50% collision probability at 65,000 runs per board name.
Use 12 characters:
```python
import uuid
run_id  = str(uuid.uuid4()).replace('-', '')[:12]  # e.g. "a3f9c12e8b4d"
run_dir = os.path.join(base_dir, "runs", board_name, run_id)
os.makedirs(run_dir, exist_ok=True)
```

### latest_run_id.txt (cross-platform — no symlinks)
```python
board_runs_dir = os.path.join(base_dir, "runs", board_name)
os.makedirs(board_runs_dir, exist_ok=True)
latest_file = os.path.join(board_runs_dir, "latest_run_id.txt")
with open(latest_file, 'w', encoding='utf-8') as f:
    f.write(run_id)
```
Plain text file. No symlinks — symlinks require elevated privileges on Windows.

### Atomic Write Helper (in `utils.py`)
```python
def atomic_write_json(path: str, data: dict) -> None:
    """Write JSON atomically. Safe on POSIX and Windows (same volume)."""
    tmp_path = path + ".tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4)
    os.replace(tmp_path, path)  # os.replace() — NOT os.rename() (Windows-safe)
```
Replace ALL `json.dump()` calls that write to disk with `atomic_write_json()`.
Covers: `parsed_board.json`, `agent_manifest.json`, `safety_certification.json`,
`strategic_report.json`, all `agent_reports/*.json`, all per-iteration snapshots.

**Note:** `os.rename()` on Windows raises `FileExistsError` if destination exists.
`os.replace()` is atomic on both POSIX and Windows (same volume). Always use `os.replace()`.

### What This Does NOT Change
- `PCBAnalysisFlow` logic
- Agent or engine code
- File names themselves — only the directory they live in changes

---

## Change 3 — Tracer (`tracer.py` — new file)

### What Changes
New `RunTracer` class. Thread-safe JSONL writer using a queue + dedicated writer thread.

### Full Implementation Spec

```python
class RunTracer:
    def __init__(self, run_dir: str):
        self._queue        = queue.Queue()
        self._path         = os.path.join(run_dir, "run_trace.jsonl")
        self._all_events   = []   # in-memory copy for run_summary
        self._writer_thread = threading.Thread(
            target=self._writer_loop, daemon=True, name="RunTracerWriter"
        )
        self._writer_thread.start()

    def log(self, event: dict) -> None:
        """Thread-safe. Called from any thread."""
        event["timestamp"] = datetime.utcnow().isoformat()
        # CORRECTED: do NOT append to _all_events here. If log() and write_summary()
        # are called concurrently from different threads, the list append in log() and
        # the iteration in write_summary() can race (list.append is GIL-safe for
        # the append itself, but iteration while appending is not safe on all Python
        # implementations). Append happens in the writer thread only — serialized.
        self._queue.put(event)

    def _writer_loop(self) -> None:
        """Single dedicated writer thread. CORRECTED: handles exceptions without dying."""
        try:
            with open(self._path, 'a', encoding='utf-8') as f:
                while True:
                    event = self._queue.get()
                    if event is None:   # shutdown sentinel
                        break
                    try:
                        f.write(json.dumps(event) + "\n")
                        f.flush()
                        # Append AFTER successful write — serialized in writer thread,
                        # no race with write_summary() which reads _all_events.
                        self._all_events.append(event)
                    except Exception as e:
                        # Do NOT let a write error kill the writer thread.
                        # Log to stderr and continue — losing one event is better
                        # than losing all subsequent events.
                        print(f"[RunTracer] Write error (event skipped): {e}",
                              file=sys.stderr)
        except Exception as e:
            # Fatal: could not open file at all (permissions, disk full at open time)
            print(f"[RunTracer] Fatal writer thread error: {e}", file=sys.stderr)
            # Thread exits. Subsequent log() calls queue events that are never written.
            # Acceptable — document: "trace events queued after a fatal write error
            # are not persisted. Check run_trace.jsonl for truncation."

    def close(self) -> None:
        self._queue.put(None)
        self._writer_thread.join(timeout=5)  # don't hang forever on exit

    def write_summary(self, extra: dict) -> None:
        prompt_tokens     = sum(e.get("prompt_tokens", 0)     for e in self._all_events)
        completion_tokens = sum(e.get("completion_tokens", 0) for e in self._all_events)
        summary = {
            "total_prompt_tokens":     prompt_tokens,
            "total_completion_tokens": completion_tokens,
            "total_llm_calls":         len(self._all_events),
            **extra,
        }
        summary_path = os.path.join(os.path.dirname(self._path), "run_summary.json")
        atomic_write_json(summary_path, summary)
```

### Event Schema
```python
{
    "timestamp":                   "2025-01-15T10:23:45.123Z",
    "agent_name":                  "power_integrity_agent",
    "iteration":                   2,
    "phase":                       "sub_agent" | "strategic_engineer" |
                                   "validator" | "planner" | "report",
    "prompt_tokens":               4218,    # from API response usage field — exact
    "completion_tokens":           847,     # from API response — exact
    "latency_ms":                  3412,
    "status":                      "success" | "retry" | "failed",
    "retry_count":                 0,
    "context_injection_size_chars": 3200   # from MemoryLayer output, if applicable
}
```

**Token counts must be exact** (from `usage.prompt_tokens` / `usage.completion_tokens`
in the API response). The common heuristic of `len(text) // 4` is off by 20–40% on
technical content with component refs, net names, and JSON — unacceptable for cost
accounting. Extract from the raw API response in `crew_kickoff_with_retry()`.

### Lifecycle
- `RunTracer` is instantiated in `main()` after `run_dir` is created
- Passed into `PCBAnalysisFlow.__init__()` and then into `ValidatorPipeline.__init__()`
- `tracer.close()` called at end of `main()` in a `finally` block (not just at loop end)
  so it always runs even on exception:
```python
tracer = RunTracer(run_dir)
try:
    flow = PCBAnalysisFlow(..., tracer=tracer)
    final_status = flow.kickoff()
finally:
    tracer.write_summary({...})
    tracer.close()
```

### What This Does NOT Change
- Any agent logic or output schemas

---

## Change 4 — MemoryLayer (`memory_layer.py`)

### Three Independent Fixes

#### Fix A — Remove Auto-Escalation, Replace with Persistence Flag

**Remove** the logic that sets `severity = "high"` when `iteration_count >= 3`.

**Add** `"persistent_unresolved": bool` to each issue lifecycle entry:
```python
issue_lifecycle[key]["persistent_unresolved"] = (
    issue_lifecycle[key]["iteration_count"] >= 3
)
```

**Change in `build_agent_context()`** — when injecting a persistent issue, use this
template (the retraction sentence is mandatory — without it, agents treat memory
injections as facts to re-confirm rather than hypotheses to test):
```
⚠ PERSISTENT UNRESOLVED — flagged in {N} iterations:
  Component: {ref}
  Prior finding: {description}

  Re-examine this component rigorously with fresh eyes.
  → If you still find evidence of this issue, report it with specific supporting data.
  → If you NO LONGER find evidence, explicitly state:
    "Prior finding retracted — [reason it no longer applies or was incorrect]."

  Do NOT simply repeat the prior finding without re-examining the evidence.
```

#### Fix B — Simplify Persistence Key (CORRECTED — drop keyword classifier)

**Old key:** `f"{agent_name}::{component_ref}"`

**New key:** `f"{component_ref}"` — component ref only.

**Why the keyword classifier was removed:** LLM agents describe the same issue with
variable language across iterations, especially after memory injection changes their
framing. "Voltage rail missing pull-down" and "pull-down resistor on enable pin absent"
are the same issue but produce different classifier keys. The counter never reaches 3.
The persistence flag never triggers. The classifier is unreliable on LLM-generated text.

**The simpler key is correct:** If the same component keeps appearing in findings
across iterations, that IS the persistence signal — regardless of issue category.
A component with two distinct issues shares one persistence counter, which loses
some granularity but gains reliability. For the actual use case ("is this component
persistently flagged?"), this is the right tradeoff.

#### Fix C — Thread Safety

Add `self._lock = threading.Lock()` in `MemoryLayer.__init__()`.

Lock ALL public methods, both reads and writes:
```python
def record(self, agent_name, result, iteration):
    with self._lock:   # Thread-safe: called from parallel Stage A threads
        ...

def build_agent_context(self, agent_name):
    with self._lock:   # Thread-safe: may be called during parallel execution
        ...

def get_all_issues(self):
    with self._lock:   # Thread-safe: future monitoring threads may call this
        ...
```

Lock ALL public methods, not just write methods. If a monitoring thread or progress
reporter is added later, read methods without locks will race with concurrent `record()`
calls in multi-step operations. The performance cost (in-memory dict operations) is
microseconds. The correctness benefit is permanent.

### What This Does NOT Change
- The 5000-char cap and smart truncation logic (deferred)
- The `agent_history` append-only structure
- `MemoryLayer.from_dict()` / `to_dict()` serialization

---

## Change 5 — DynamicAgentEngine (`dynamic_agent_engine.py`)

### Two Fixes

#### Fix A — Exact Ref Prompt Instruction

Add to the `backstory` field of every sub-agent's CrewAI `Agent` constructor
(backstory = persistent identity, not a per-run task instruction):

```
STRUCTURED OUTPUT FIELDS — EXACT REFS REQUIRED:
In the fields `component_or_net`, `target_component_or_net`, and `components_analyzed`,
use ONLY the exact reference designator or net name as it appears in the board data
provided to you (e.g., "U1", "C3", "R12", "/VCC_3V3").
Do NOT write descriptions ("the main IC", "the power capacitor", "the 3V3 rail").
If you are uncertain which exact ref applies to a claim, OMIT that entry rather
than guessing. An omitted entry is auditable. A wrong ref silently corrupts analysis.
```

#### Fix B — Post-Run Validation of `components_analyzed`

After each agent's crew returns, before storing to `memory["all_agent_results"]`:

```python
def _validate_agent_output(self, agent_name: str, result: dict,
                            agent_def: dict) -> tuple[dict, str | None]:
    """
    Returns (result, warning_code | None).
    warning_code: "RETRY_EMPTY_COVERAGE" | "LOW_COVERAGE_CLEAN" | None
    """
    analyzed = result.get("components_analyzed", [])
    status   = result.get("status", "no_issues")
    issues   = result.get("issues", [])

    # Case 1 & 2: Empty components_analyzed — malformed output or agent ran nothing
    if len(analyzed) == 0:
        return result, "RETRY_EMPTY_COVERAGE"

    # Case 3: Low coverage relative to declared scope + vacuously clean
    scope_refs  = self._get_agent_scope_refs(agent_def)  # refs in required_context_chunks
    scope_size  = len(scope_refs)
    covered     = len(analyzed)
    if scope_size > 0 and covered < 0.5 * scope_size:
        if status == "no_issues" and len(issues) == 0:
            result["coverage_warning"] = "LOW_COVERAGE_CLEAN"
            return result, "LOW_COVERAGE_CLEAN"

    return result, None

def _get_agent_scope_refs(self, agent_def: dict) -> set:
    """Returns the set of component refs in this agent's required_context_chunks."""
    # Extract refs by looking up each chunk key against parsed_data["components"]
    # Required_context_chunks are chunk identifiers like "component_U1", "nets", etc.
    scope = set()
    for chunk in agent_def.get("required_context_chunks", []):
        if chunk.startswith("component_"):
            ref = chunk[len("component_"):]
            scope.add(ref)
    return scope
```

**On `RETRY_EMPTY_COVERAGE`:** Re-run once (max 1 retry) with added task instruction:
```
MANDATORY: Populate `components_analyzed` with every component ref you examined,
including those with no issues. An empty list means your analysis is invisible to
the QA system and will be treated as a failed run.
```
If retry also returns empty → add to `memory["failed_agents"]` as before.

**On `LOW_COVERAGE_CLEAN`:** Do NOT retry. Store with `coverage_warning` field.
Low coverage + clean status is a valid output that is suspicious — not a malformed
one. Retrying produces either the same result or conflicting outputs from the same
agent on the same iteration. Neither is useful.
The warning is passed through to `ValidatorContextBuilder` (Change 7) which surfaces
it in `CompletenessChecker` (Change 9).

### What This Does NOT Change
- ThreadPoolExecutor batching logic
- How results are stored in memory after validation passes
- The failed_agents re-queue logic in `main.py`

---

## Change 6 — StrategicEngineer Part A (`strategic_engineer.py`)

### Two Fixes

#### Fix A — Strip `chain_of_thought_reasoning` Before SE Receives Agent Reports

In `aggregate_and_detect_conflicts()`, before building the prompt:
```python
def _strip_verbose_fields(self, agent_results: dict) -> dict:
    """Remove fields SE doesn't need. Reduces context ~40% on typical boards."""
    stripped = {}
    for agent_name, result in agent_results.items():
        stripped[agent_name] = {
            "agent_name":          result.get("agent_name"),
            "status":              result.get("status"),
            "severity":            result.get("severity"),
            "issues":              result.get("issues", []),
            "recommendations":     result.get("recommendations", []),
            "components_analyzed": result.get("components_analyzed", []),
            "coverage_warning":    result.get("coverage_warning"),
            # chain_of_thought_reasoning intentionally excluded —
            # SE needs conclusions, not narration. Sending CoT also biases SE
            # toward weighting agents by how confidently they narrated their
            # reasoning rather than the factual content of their findings.
        }
        if result.get("confidence_note"):
            # Optional field (max 200 chars) for key uncertainties
            stripped[agent_name]["confidence_note"] = result["confidence_note"][:200]
    return stripped
```
Call at the top of `aggregate_and_detect_conflicts()`. The full results (with CoT)
remain in `memory["all_agent_results"]` — only the SE's copy is stripped.

#### Fix B — Python Pre-Check for Conflict Candidates (LOGIC BUG FIXED)

Before the LLM conflict call, find candidate conflicts deterministically:

```python
def _find_conflict_candidates(self, stripped_results: dict) -> list[dict]:
    """
    Deterministic pre-check. Finds pairs of recommendations targeting the same
    component where verbs are provably contradictory.
    Returns candidates for LLM confirmation only — LLM does NOT freely generate conflicts.
    """
    CONTRADICTORY_PAIRS = [
        ({"add", "install", "place"},       {"remove", "delete", "eliminate"}),
        ({"increase", "raise", "higher"},   {"decrease", "reduce", "lower"}),
        ({"enable", "connect"},             {"disable", "disconnect", "isolate"}),
        ({"pull up", "pull-up"},            {"pull down", "pull-down"}),
    ]

    # Group recommendations by target component/net
    by_target: dict = {}
    for agent_name, result in stripped_results.items():
        for rec in result.get("recommendations", []):
            target = rec.get("target_component_or_net", "")
            if target:
                by_target.setdefault(target, []).append({
                    "agent":          agent_name,
                    "recommendation": rec.get("recommendation", "")
                })

    candidates = []
    for target, recs in by_target.items():
        if len(recs) < 2:
            continue
        for i, rec_a in enumerate(recs):
            for rec_b in recs[i+1:]:
                text_a = rec_a["recommendation"].lower()
                text_b = rec_b["recommendation"].lower()
                for set_x, set_y in CONTRADICTORY_PAIRS:
                    # CORRECTED: check both directions of the contradiction
                    # Direction 1: A has set_x terms AND B has set_y terms
                    a_has_x = any(w in text_a for w in set_x)
                    b_has_y = any(w in text_b for w in set_y)
                    # Direction 2: A has set_y terms AND B has set_x terms
                    a_has_y = any(w in text_a for w in set_y)
                    b_has_x = any(w in text_b for w in set_x)
                    if (a_has_x and b_has_y) or (a_has_y and b_has_x):
                        candidates.append({
                            "target":  target,
                            "agent_a": rec_a["agent"],
                            "rec_a":   rec_a["recommendation"],
                            "agent_b": rec_b["agent"],
                            "rec_b":   rec_b["recommendation"],
                        })
    return candidates
```

If `candidates` is empty → skip LLM conflict detection entirely:
```python
conflict_report = {
    "conflict_detected": False,
    "conflicts": [],
    "source": "no_candidates_found"
}
```

Otherwise pass only `candidates` to LLM:
```
For each candidate conflict, confirm: is this a real conflict or not?
Do NOT generate conflicts beyond these candidates.
For each: state "confirmed" or "dismissed" and explain in one sentence.
```

### What This Does NOT Change
- `aggregate_and_detect_conflicts()` return schema
- `decide_rerun()` — handled in Change 7

---

## Change 7 — StrategicEngineer Part B + ValidatorContextBuilder

### Two Additions

#### Addition A — `ValidatorContextBuilder` (standalone class in `strategic_engineer.py`)

Reviewer confirmed: standalone class is cleaner than a method on SE. One job, one class,
independently testable. Place in `strategic_engineer.py` for now (avoids a new file).

```python
class ValidatorContextBuilder:
    """
    Pure Python. No LLM. Builds minimal data slices for micro-validators.
    Called once per iteration before ValidatorPipeline runs.
    """
    def __init__(self, run_dir: str):
        self.ground_truth_file = os.path.join(run_dir, "parsed_board.json")

    def build(self, strategic_report: dict, memory: dict) -> "ValidatorContext":
        board = self._load_board()
        return ValidatorContext(
            # Ground truth slices
            all_refs             = self._extract_all_refs(board),
            all_net_names        = self._extract_all_nets(board),
            normalized_net_map   = self._build_normalized_net_map(board),
            net_connectivity     = self._extract_cited_net_connectivity(board, strategic_report, memory),
            component_nets       = self._extract_cited_component_nets(board, strategic_report, memory),
            component_catalog    = self._extract_component_catalog(board),
            power_net_names      = board.get("parser_metadata", {}).get("power_net_names", []),

            # Coverage
            agent_coverage       = self._build_agent_coverage(memory),
            covered_refs         = self._build_covered_refs(memory),
            uncoverable_refs     = set(memory.get("uncoverable_components", [])),
            low_coverage_agents  = self._find_low_coverage_agents(memory),

            # Pre-extracted claims for HallucinationChecker
            cited_refs                  = self._extract_cited_refs(strategic_report, memory),
            cited_connectivity_claims   = self._extract_connectivity_claims(strategic_report, memory),

            # For CertificationAgent
            conflict_report             = strategic_report.get("conflict_report", {}),
            iteration                   = memory.get("iteration", 0),
            all_real_agents             = self._get_all_real_agents(memory),
            prior_feedback_history      = self._get_prior_feedback(memory),
            accumulated_must_cover      = self._get_accumulated_must_cover(memory),
            uncoverable                 = list(memory.get("uncoverable_components", [])),

            # Board complexity for convergence check
            ic_count             = self._count_ics(board),
            type_inference_rate  = board.get("parser_metadata", {}).get("type_inference_rate", 1.0),
        )
```

**Key implementation notes:**

- `net_connectivity` and `component_nets` are PRE-FILTERED: only include nets and refs
  that agents actually cited. A board with 300 nets where agents cited 20 → validator
  gets 20 entries, not 300.

- `cited_refs` is extracted from the STRUCTURED fields only:
  `issues[].component_or_net` and `recommendations[].target_component_or_net` from
  all agent results in `memory["all_agent_results"]`.

- `cited_connectivity_claims` uses keyword over-extraction (safe direction):
  any issue text containing: `connected`, `unconnected`, `floating`, `net`, `pin`,
  `rail`, `powered`, `tied` → include as a candidate connectivity claim.
  False positives produce extra LLM checks (minor cost).
  False negatives (missed checks) produce real risk.

- `prior_feedback_history` — trimmed to last 2 iterations only.

- `normalized_net_map` — see normalization method below.

**Net name normalization:**
```python
def _normalize_net_name(self, net_name: str) -> str:
    """Strip leading /, lowercase, strip _, -, spaces for alias matching."""
    return re.sub(r'[/_\-\s]', '', net_name.lstrip('/').lower())

def _build_normalized_net_map(self, board: dict) -> dict:
    """Returns {normalized_name: canonical_name}."""
    result = {}
    for net in board.get("nets", []):
        name = net.get("name", "")
        if name:
            normalized = self._normalize_net_name(name)
            result[normalized] = name
    return result
```
This resolves aliases: `VCC3V3`, `/VCC_3V3`, `vcc3v3`, `VCC-3V3` all normalize to
the same key and resolve to the canonical board net name. Prevents false hallucination
flags where an agent correctly references a net by a common alias.

#### Addition B — Split `decide_rerun()` into Python Routing + Narrow LLM

**New structure:**
```python
def decide_rerun(self, validator_feedback: dict, memory: dict) -> dict:
    # Step 1: Deterministic routing (no LLM)
    agents_to_rerun, reassignment_candidates = self._route_reruns_python(
        validator_feedback, memory
    )
    # Step 2: Narrow LLM call — instruction text + reassignment decisions only
    updated_instructions, uncoverable = self._generate_instructions_llm(
        agents_to_rerun, reassignment_candidates, validator_feedback, memory
    )
    return {
        "agents_to_rerun":        agents_to_rerun,
        "updated_instructions":   updated_instructions,
        "rationale":              "...",
        "uncoverable_components": uncoverable,
    }
```

**`_route_reruns_python()` — all deterministic, no LLM:**
```python
def _route_reruns_python(self, validator_feedback, memory):
    agents_to_rerun      = set()
    reassignment_candidates = []
    all_real_agents      = set(memory.get("all_agent_results", {}).keys())
    manifest_scope       = self._load_manifest_scope()

    # Rule 1: Any agent named in feedback strings → rerun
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

    # Rule 3: Failed agents from prior iteration → always rerun
    agents_to_rerun.update(memory.get("failed_agents", {}).keys())

    return list(agents_to_rerun), reassignment_candidates
```

**`_is_stuck()` — fully defined (was missing in original plan):**
```python
def _is_stuck(self, agent_name: str, ref: str, memory: dict) -> bool:
    """
    Returns True if the same ref appeared in must_cover in the last 2 consecutive
    iterations AND the agent attempted it (ref in components_analyzed) both times.

    Reads memory["must_cover_history"] — a list of dicts per iteration:
    [{"must_cover": [...], "agents_attempted": {ref: [agent_names]}}]

    must_cover_history is maintained in main.py at the end of each iteration:
        memory["must_cover_history"].append({
            "must_cover": validator_feedback.get("must_cover", []),
            "agents_attempted": {
                ref: [
                    name for name, result in memory["all_agent_results"].items()
                    if ref in result.get("components_analyzed", [])
                ]
                for ref in validator_feedback.get("must_cover", [])
            }
        })

    NOTE — ordering: must_cover_history is appended AFTER decide_rerun() is called
    (at the very end of the iteration in main.py). On iteration N, this method
    therefore reads history entries from iterations [N-2, N-1] — it is always
    one iteration behind the current state. This is intentional: it gives the
    agent one extra iteration of grace before escalating to reassignment.
    First possible True return is at iteration 3 (needs 2 prior entries).
    """
    history = memory.get("must_cover_history", [])
    if len(history) < 2:
        return False
    last_two = history[-2:]
    for record in last_two:
        if ref not in record.get("must_cover", []):
            return False
        attempted = record.get("agents_attempted", {}).get(ref, [])
        if agent_name not in attempted:
            return False
    return True
```

**`main.py` must maintain `memory["must_cover_history"]`** — add at the end of each
iteration (after validator runs, before iteration counter increments):
```python
memory.setdefault("must_cover_history", []).append({
    "must_cover": validator_feedback.get("must_cover", []),
    "agents_attempted": {
        ref: [
            name for name, result in memory["all_agent_results"].items()
            if ref in result.get("components_analyzed", [])
        ]
        for ref in validator_feedback.get("must_cover", [])
    }
})
```

**`_generate_instructions_llm()` — narrow LLM call:**
Input: `agents_to_rerun` + their specific feedback strings + must_cover refs they
need to cover + reassignment candidates (with agent role/goal and component metadata).
Nothing else — no full strategic report, no board data.
Output: `updated_instructions` dict + `uncoverable_components` list.

### What This Does NOT Change
- `decide_rerun()` return schema — identical for `main.py`
- `aggregate_and_detect_conflicts()` return schema

---

## Change 8 — HallucinationChecker (`validator_agent.py`)

### New Class

```python
class HallucinationChecker:
    def __init__(self, llm):
        self.llm = llm

    def run(self, ctx: "ValidatorContext") -> "HallucinationResult":
        existence     = self._check_existence(ctx)
        connectivity  = self._check_connectivity_llm(ctx) if ctx.cited_connectivity_claims else []
        return HallucinationResult(
            existence_hallucinations     = existence,
            connectivity_hallucinations  = connectivity,
        )
```

#### `_check_existence()` — Python only, no LLM
```python
def _check_existence(self, ctx) -> list[dict]:
    hallucinations = []
    for agent_name, ref in ctx.cited_refs:
        # 1. Exact match
        if ref in ctx.all_refs or ref in ctx.all_net_names:
            continue
        # 2. Normalized net alias match
        normalized = normalize_net_name(ref)
        if normalized in ctx.normalized_net_map:
            continue
        # 3. Not found — hallucination. Add closest match for actionability.
        closest_ref = _find_closest(ref, ctx.all_refs)
        closest_net = _find_closest(ref, ctx.all_net_names)
        hallucinations.append({
            "agent_name":  agent_name,
            "claimed_ref": ref,
            "verdict": (
                f"'{ref}' not found in board components or nets. "
                f"Closest component ref: {closest_ref or 'none'}. "
                f"Closest net: {closest_net or 'none'}."
            )
        })
    return hallucinations
```

```python
def _find_closest(query: str, candidates: set, max_distance: int = 2) -> str | None:
    """Simple edit-distance closest match. Returns None if no match within max_distance."""
    best, best_dist = None, max_distance + 1
    for c in candidates:
        d = _edit_distance(query.upper(), c.upper())
        if d < best_dist:
            best, best_dist = c, d
    return best


def _edit_distance(a: str, b: str) -> int:
    """Standard Levenshtein distance. Module-level — shared by HallucinationChecker."""
    if len(a) < len(b):
        return _edit_distance(b, a)
    if len(b) == 0:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            curr.append(min(
                prev[j]     + (ca != cb),   # substitution
                prev[j + 1] + 1,            # deletion
                curr[j]     + 1,            # insertion
            ))
        prev = curr
    return prev[-1]
```

**Why closest match matters:** An agent writing "U01" when the board has "U1" will
get a hallucination flag. The closest match tells the developer immediately that it's
a formatting issue, not a genuine hallucination. Makes debugging fast.

#### `_check_connectivity_llm()` — Narrow LLM call
Input to LLM: only the cited connectivity claims with their specific ground truth slices:
```python
{
  "claims_to_verify": [
    {
      "agent":                         "power_integrity_agent",
      "ref":                           "U1",
      "claim_text":                    "U1 is powered only by the 3.3V rail",
      "ground_truth_component_nets":   ctx.component_nets.get("U1", []),
      "ground_truth_net_members": {
          net: ctx.net_connectivity.get(net, [])
          for net in ctx.component_nets.get("U1", [])
      }
      # Both component_nets AND net_connectivity for relational claims:
      # "U1 is the only thing on VCC_3V3" requires net membership, not just U1's nets
    }
  ]
}
```

Pass both `component_nets[ref]` AND `net_connectivity[net]` for each claim.
Relational claims ("X is the only component on net Y") require full net membership.

LLM instruction:
```
Verify each claim against the ground truth data provided.
Use ONLY the ground truth in this prompt — not prior knowledge.
For each claim: state "verified" or "hallucination" and cite the specific
ground truth field that confirms or refutes it.
```

### Output Schema
```python
class HallucinationResult(BaseModel):
    existence_hallucinations:    list[ExistenceHallucination]
    connectivity_hallucinations: list[ConnectivityHallucination]
```

---

## Change 9 — CompletenessChecker (`validator_agent.py`)

### New Class

```python
class CompletenessChecker:
    _PASSIVE_PREFIXES = ("R", "C", "FB", "MH", "TP", "J", "H", "FID", "RN", "F")
    _CRITICAL_TYPES   = {
        "microcontroller", "regulator", "rf_ic", "crystal",
        "sensor", "power_ic", "driver", "oscillator", "ic"
    }
    _PASSIVE_TYPES = {
        "resistor", "capacitor", "ferrite", "testpoint",
        "connector", "fiducial"
    }

    def __init__(self, llm):
        # Guard: "connector" must NEVER be in _CRITICAL_TYPES — it gets special handling
        # in _classify_deterministic() (power net check). If someone adds it to
        # _CRITICAL_TYPES thinking "connectors matter", the power connector logic silently
        # becomes dead code. Assert here to catch that at startup, not at runtime.
        assert "connector" not in self._CRITICAL_TYPES, (
            "connector must not be in _CRITICAL_TYPES — "
            "it receives dedicated power-net handling in _classify_deterministic()"
        )
        self.llm = llm

    def run(self, ctx: "ValidatorContext") -> "CompletenessResult":
        uncovered              = self._find_uncovered(ctx)
        auto_ok, needs_llm     = self._classify_deterministic(uncovered, ctx)
        llm_results            = self._classify_llm(needs_llm, ctx) if needs_llm else []
        return self._build_result(auto_ok, llm_results, ctx)
```

#### `_find_uncovered()` — Python
```python
def _find_uncovered(self, ctx):
    return [
        ref for ref in ctx.component_catalog
        if ref not in ctx.covered_refs and ref not in ctx.uncoverable_refs
    ]
```

#### Module-level `normalize_net_name()` (CORRECTED — shared function)
Both `ValidatorContextBuilder` and `CompletenessChecker` need net normalization.
Defining it as a method on `ValidatorContextBuilder` and calling `self._normalize_net()`
inside `CompletenessChecker` creates an illegal dependency (checker imports the builder
just for a utility function). Extract to module-level in `validator_agent.py`:

```python
import re as _re

def normalize_net_name(net_name: str) -> str:
    """Strip leading /, lowercase, collapse _, -, spaces. Module-level shared utility."""
    return _re.sub(r'[/_\-\s]', '', net_name.lstrip('/').lower())
```

`ValidatorContextBuilder._normalize_net_name()` and `CompletenessChecker._normalize_net()`
both become thin calls to this module-level function. The `_build_normalized_net_map()`
method in `ValidatorContextBuilder` calls `normalize_net_name()` directly.

#### `_classify_deterministic()` — Python (CORRECTED: power connector check added)
Component type check takes precedence over prefix. Prefix used only as fallback
when type is "unknown". Power connector check runs before auto_ok assignment.

```python
def _classify_deterministic(self, uncovered, ctx):
    auto_ok    = []
    needs_llm  = []
    for ref in uncovered:
        catalog    = ctx.component_catalog.get(ref, {})
        comp_type  = catalog.get("component_type", "unknown")

        # 1. Type-based classification (most reliable)
        if comp_type in self._CRITICAL_TYPES:
            needs_llm.append(ref)
            continue
        if comp_type in self._PASSIVE_TYPES and comp_type != "connector":
            # Connectors need the power net check before auto_ok
            auto_ok.append(ref)
            continue

        # 2. Connector power check (ADDED — J* connectors on power nets are critical)
        if comp_type == "connector" or (comp_type == "unknown" and
                ref.upper().startswith("J")):
            comp_nets = ctx.component_nets.get(ref, [])
            normalized_power = {normalize_net_name(p) for p in ctx.power_net_names}
            touches_power = any(
                net in ctx.power_net_names
                or normalize_net_name(net) in normalized_power
                for net in comp_nets
            )
            if touches_power:
                needs_llm.append(ref)  # Power connector — analyze
            else:
                auto_ok.append(ref)    # Signal/debug connector — skip
            continue

        # 3. Unknown type — fall back to prefix
        if comp_type == "unknown":
            if any(ref.upper().startswith(p) for p in self._PASSIVE_PREFIXES):
                auto_ok.append(ref)
            else:
                needs_llm.append(ref)
            continue

        # 4. All other types
        needs_llm.append(ref)

    return auto_ok, needs_llm
```

#### `_classify_llm()` — Narrow LLM call
Input: only `{ref, value, footprint, component_type}` for each `needs_llm` ref.
Typically 3–10 refs. Well under 1000 tokens.
Question: "must_cover" (real engineering risk) or "ok_to_skip" (low significance).

#### Low Coverage Agent Flagging
In `_build_result()`, agents with `coverage_warning = "LOW_COVERAGE_CLEAN"` appear
in `missing_checks` with:
`"{agent_name} analyzed only {N}/{M} components in its declared scope with no issues
found — coverage may be insufficient."`

### Output Schema
```python
class CompletenessResult(BaseModel):
    missing_checks:           list[str]   # all uncovered with why-it-matters notes
    must_cover:               list[str]   # plain refs only e.g. ["U3", "U5"]
    low_coverage_agent_notes: list[str]   # notes about LOW_COVERAGE_CLEAN agents
```

---

## Change 10 — CertificationAgent (`validator_agent.py`)

### New Class

#### `CertificationInput` Schema (Pydantic — enforced at function boundary)
```python
class CertificationInput(BaseModel):
    hallucinations:          list[dict]        # MERGED in Python before this point
    completeness_result:     CompletenessResult
    conflict_report:         dict              # SE's output, passed through unchanged
    all_real_agents:         list[str]         # ONLY valid names for feedback[]
    prior_feedback_history:  list[dict]        # last 2 iterations only
    accumulated_must_cover:  list[str]
    iteration:               int
    # ── ARCHITECTURAL CONSTRAINT ──────────────────────────────────────────────
    # DO NOT add raw board data, raw agent reports, net_connectivity maps,
    # component lists, or full strategic_report text to this model or its sub-models.
    # If you feel you need to add such a field, that is a design smell —
    # the data should be pre-processed into a structured form by ValidatorContextBuilder.
    # Adding raw data here will silently rebuild the monolithic validator.
    # See IMPLEMENTATION_PLAN.md — Change 10.
```

**Hallucination lists merged in Python before CertificationAgent (CORRECTED):**
In `ValidatorPipeline.run()`, before constructing `CertificationInput`:
```python
# Merge in Python — do NOT let the LLM do list merging
all_hallucinations = (
    [h.model_dump() for h in halluc_result.existence_hallucinations] +
    [h.model_dump() for h in halluc_result.connectivity_hallucinations]
)
```
The LLM cannot merge structured lists more reliably than Python, and re-interpretation
during merging is a real failure mode. Keep LLM responsibility to judgment only.

#### Token Budget Guard
```python
def certify(self, inputs: CertificationInput) -> dict:
    serialized       = inputs.model_dump_json()
    estimated_tokens = len(serialized) // 4

    if estimated_tokens > 3000:
        logger.warning(
            f"CertificationInput approaching budget: ~{estimated_tokens} tokens. "
            f"Check that no raw data was added to sub-models."
        )
    # Hard stop at 4000 (CORRECTED from 3000 — complex bad boards can legitimately
    # reach ~2400 tokens; 4000 gives headroom, 3000 was too tight)
    assert estimated_tokens < 4000, (
        f"CertificationInput exceeds architectural budget (~{estimated_tokens} tokens). "
        f"Raw board data or agent reports may have been added to sub-models. "
        f"This is an architectural guard — see IMPLEMENTATION_PLAN.md Change 10."
    )
    ...
```

#### What CertificationAgent's LLM Receives
```
HALLUCINATIONS: {all_hallucinations}          ← already merged list
COVERAGE GAPS: {completeness_result.missing_checks}
MUST COVER: {completeness_result.must_cover}
LOW COVERAGE AGENTS: {completeness_result.low_coverage_agent_notes}
CONFLICTS (SE-detected — do NOT re-detect or modify): {conflict_report}
ACTUAL AGENTS (use ONLY these names in feedback): {all_real_agents}
PRIOR FEEDBACK: {prior_feedback_history}
ACCUMULATED MUST COVER: {accumulated_must_cover}
ITERATION: {iteration}

YOUR JOB:
1. Set hallucinations from the merged list above
2. Set missing_checks and must_cover from completeness result
3. Pass conflicts through from conflict_report unchanged
4. Write targeted feedback per agent — ONLY names from ACTUAL AGENTS list
5. Determine status: approved if zero hallucinations + empty must_cover + no conflicts
6. Write chain_of_thought_reasoning covering all 5 audit dimensions
```

**Post-LLM Python validation of feedback agent names:**
```python
real_agent_names = set(inputs.all_real_agents)
validated_feedback = []
for fb in res_dict.get("feedback", []):
    agent_in_fb = fb.split(":")[0].strip()
    if agent_in_fb in real_agent_names:
        validated_feedback.append(fb)
    else:
        logger.warning(f"CertificationAgent feedback targets unknown agent: '{agent_in_fb}' — dropped")
res_dict["feedback"] = validated_feedback
```

---

## Change 11 — ValidatorPipeline (`validator_agent.py`)

### Replaces `ValidatorAgent` as the Orchestrator

```python
class ValidatorPipeline:
    def __init__(self, run_dir: str, model_name: str,
                 context_builder: "ValidatorContextBuilder",
                 debug_mode:      bool = True,
                 tracer:          "RunTracer | None" = None):
        self.run_dir         = run_dir
        self.model_name      = model_name   # store name, not instance (thread safety)
        self.context_builder = context_builder
        self.debug_mode      = debug_mode
        self.tracer          = tracer

    def run(self, strategic_report: dict, memory: dict | None = None) -> dict:
        memory = memory or {}

        # Step 1: Build minimal context (deterministic, no LLM)
        ctx = self.context_builder.build(strategic_report, memory)

        # Step 2: Parallel micro-validators
        # CORRECTED: each checker instantiates its own LLM — do not share across threads
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_halluc   = pool.submit(
                HallucinationChecker(LLM(model=self.model_name, temperature=0.0)).run, ctx
            )
            f_complete = pool.submit(
                CompletenessChecker(LLM(model=self.model_name, temperature=0.0)).run, ctx
            )
        halluc_result   = f_halluc.result()    # re-raises any exception from the thread
        complete_result = f_complete.result()

        # Step 3: Merge hallucination lists in Python (not inside LLM)
        all_hallucinations = (
            [h.model_dump() for h in halluc_result.existence_hallucinations] +
            [h.model_dump() for h in halluc_result.connectivity_hallucinations]
        )

        # Step 4: CertificationAgent — structured inputs only
        cert_inputs = CertificationInput(
            hallucinations          = all_hallucinations,
            completeness_result     = complete_result,
            conflict_report         = ctx.conflict_report,
            all_real_agents         = ctx.all_real_agents,
            prior_feedback_history  = ctx.prior_feedback_history,
            accumulated_must_cover  = ctx.accumulated_must_cover,
            iteration               = ctx.iteration,
        )
        res_dict = CertificationAgent(
            self.run_dir,
            LLM(model=self.model_name, temperature=0.0)
        ).certify(cert_inputs)

        # Step 5: Hard rules (deterministic Python — unchanged logic)
        res_dict = self._apply_hard_rules(res_dict, ctx.uncoverable)

        # Step 6: Handle approved_no_findings status
        # (convergence check in main.py treats this identically to "approved" for
        # loop exit. ReportGenerator handles it differently — see note below.)
        #
        # CORRECTED: do NOT check memory["all_agent_results"] — that dict contains only
        # the CURRENT iteration's agent outputs. A board where issues were found and
        # resolved in iteration 1 would incorrectly get "approved_no_findings" in
        # iteration 2 (because iteration 2 all_agent_results happens to be empty after
        # full-coverage reruns). Instead check strategic_report["aggregated_summary"]
        # which accumulates findings across all iterations.
        has_any_findings = bool(
            strategic_report.get("aggregated_summary", {}).get("critical_issues") or
            strategic_report.get("aggregated_summary", {}).get("medium_issues") or
            strategic_report.get("aggregated_summary", {}).get("low_issues")
        )
        if (res_dict.get("status") == "approved" and
                not res_dict.get("hallucinations") and
                not res_dict.get("must_cover") and
                not res_dict.get("conflicts") and
                not has_any_findings):
            res_dict["status"] = "approved_no_findings"

        # Step 7: Save + return
        self._log_validation_result(res_dict)
        atomic_write_json(
            os.path.join(self.run_dir, "safety_certification.json"),
            res_dict
        )
        return res_dict

    def _apply_hard_rules(self, res_dict: dict, uncoverable: list) -> dict:
        # Unchanged logic from original validator_agent.py lines 373–407:
        # - Strip passives from must_cover
        # - MUST_COVER_THRESHOLD enforcement
        # - Hallucination-blocks-approval override
        ...
        return res_dict

    def _log_validation_result(self, result: dict) -> None:
        # Unchanged from original ValidatorAgent._log_validation_result()
        ...

# Backward-compatibility alias — main.py import unchanged
ValidatorAgent = ValidatorPipeline
```

### Changes to `main.py` for ValidatorPipeline
```python
# In PCBAnalysisFlow.__init__():
self.context_builder = ValidatorContextBuilder(run_dir)
self.qa_officer      = ValidatorAgent(
    run_dir,
    MODEL,
    context_builder = self.context_builder,
    debug_mode      = DEBUG_MODE,
    tracer          = tracer,
)
```

### `approved_no_findings` — ReportGenerator Handling Required
**`main.py` convergence and loop exit:** treat `approved_no_findings` identically
to `"approved"` — both exit the loop.

**`ReportGeneratorAgent` (MUST handle explicitly):**
Pass `qa_status` as today. In `ReportGeneratorAgent`'s prompt, add:
```
If qa_status == "approved_no_findings":
  Report title: "PCB Analysis Complete — No Issues Found"
  Include section: "No issues were identified across all analyzed components.
  Note: This analysis is automated. For boards with active components, independent
  manual review is recommended before manufacturing."
  Do NOT use the standard "Issues Found and Resolved" template.

If qa_status == "approved":
  Use standard report template.
```
Treating both statuses identically in the report produces the wrong message for the
engineer — "no issues found" and "issues found and resolved" have different implications.

### DEFERRED — ReportGenerator Context Bloat
`ReportGeneratorAgent` currently receives all raw agent reports, which has the same
context overload problem as the old monolithic validator. This is a known issue but
is deferred from this refactor to limit scope. Do NOT make it worse by also passing
micro-validator intermediate outputs to the report generator. It should receive only:
SE's `aggregated_summary` + `safety_certification.json`. Nothing else new.

### What This Does NOT Change
- `self.qa_officer.run(strategic_report, memory)` call in `main.py` — identical
- `safety_certification.json` output schema — identical (plus new optional `approved_no_findings` status)
- All downstream readers of the certification

---

## Change 12 — Per-Iteration Snapshots (`main.py`)

This was missing from the original plan entirely.

### What Changes
Currently each iteration overwrites the prior iteration's output files. If the system
fails on iteration 3, you only have iteration 3 state — not the history. This makes
debugging multi-iteration failures nearly impossible.

### Per-Iteration Subdirectories
At the end of each iteration (in `_save_iteration_snapshot()`), also write to an
iteration-specific subdirectory:

```python
def _save_iteration_snapshot(run_dir, iteration, strategic_report, validator_result):
    # Existing top-level files (overwritten each iteration — latest state)
    atomic_write_json(os.path.join(run_dir, "strategic_report.json"),   strategic_report)
    atomic_write_json(os.path.join(run_dir, "safety_certification.json"), validator_result)

    # NEW: Per-iteration subdirectory (never overwritten — full history)
    iter_dir = os.path.join(run_dir, f"iter_{iteration}")
    os.makedirs(iter_dir, exist_ok=True)
    atomic_write_json(os.path.join(iter_dir, "strategic_report.json"),    strategic_report)
    atomic_write_json(os.path.join(iter_dir, "safety_certification.json"), validator_result)

    # Also snapshot agent reports for this iteration
    # CORRECTED: guard against (a) missing source — shutil.copytree is a silent no-op
    # if source doesn't exist on some platforms; (b) duplicate snapshots — copytree
    # will raise if destination already exists (e.g. if this function is called twice
    # for the same iteration due to a retry).
    agent_reports_src = os.path.join(run_dir, "agent_reports")
    agent_reports_dst = os.path.join(iter_dir, "agent_reports")
    if os.path.exists(agent_reports_src):
        if os.path.exists(agent_reports_dst):
            logger.warning(
                f"iter_{iteration} snapshot: agent_reports already snapshotted — skipping duplicate"
            )
        else:
            shutil.copytree(agent_reports_src, agent_reports_dst)
    else:
        logger.warning(
            f"iter_{iteration} snapshot: no agent_reports directory at {agent_reports_src} — snapshot incomplete"
        )
```

### Final Run Directory Structure
```
runs/
└── {board_name}/
    ├── latest_run_id.txt
    └── {run_id}/
        ├── parsed_board.json
        ├── agent_manifest.json
        ├── strategic_report.json          ← latest iteration (overwritten)
        ├── safety_certification.json      ← latest iteration (overwritten)
        ├── run_trace.jsonl
        ├── run_summary.json
        ├── final_report.md
        ├── agent_reports/                 ← latest iteration agent reports
        │   ├── power_integrity_agent.json
        │   └── ...
        ├── iter_1/
        │   ├── strategic_report.json
        │   ├── safety_certification.json
        │   └── agent_reports/
        ├── iter_2/
        │   └── ...
        └── iter_3/
            └── ...
```

---

## Change 13 — Test Suite (`tests/` directory)

### Directory Structure
```
tests/
├── unit/
│   ├── test_parser_sanity.py
│   ├── test_memory_layer_concurrency.py
│   ├── test_validator_context_builder.py
│   ├── test_rerun_routing.py
│   ├── test_passive_stripping.py
│   ├── test_components_analyzed_validation.py
│   └── test_conflict_candidates.py          ← NEW: covers the symmetric bug fix
├── integration/
│   ├── test_pipeline_structural.py
│   └── conftest.py
├── boards/
│   ├── simple_passives.kicad_pcb
│   ├── known_bad_board.kicad_pcb
│   ├── single_ic_board.kicad_pcb
│   └── README.md
└── README.md
```

### Unit Test Specifications

**`test_parser_sanity.py`:**
- Known-good file → confidence = "high", `failed_checks = []`
- Raw footprint count mismatch > 5% → `"count_mismatch"` in failed_checks
- ICs present, zero power nets → `"no_power_nets_on_active_board"` in failed_checks
- >30% unknown types → `"low_type_inference"` in failed_checks
- `confidence = "low"` causes `sys.exit(1)` in `main()` (mock `sys.exit`)
- `confidence = "medium"` logs warning but proceeds

**`test_memory_layer_concurrency.py`:**
- 10 threads concurrently call `record()` — assert all 10 writes persisted
- Mixed read/write threads — assert no KeyError or corrupt dict state
- Persistence key: same component flagged by two different agents → same counter

**`test_validator_context_builder.py`:**
- Given known board + report → `cited_refs` contains exactly structured field refs
- `net_connectivity` in context contains only cited nets, not all board nets
- Net normalization: `"VCC3V3"` resolves to canonical `"/VCC_3V3"` via normalized_net_map
- `covered_refs` is correct union of all agents' `components_analyzed`
- `power_net_names` correctly populated from `parser_metadata`

**`test_rerun_routing.py`:**
- Feedback string names "power_integrity_agent" → appears in `agents_to_rerun`
- must_cover ref has known manifest owner → owner added to `agents_to_rerun`
- must_cover ref with no manifest owner → focused_agent flag (not in `agents_to_rerun`)
- Same (agent, ref) in must_cover for 2 consecutive iterations AND agent attempted it
  → appears in `reassignment_candidates`
- Failed agents from prior iter → merged into `agents_to_rerun`
- `_is_stuck()` correctly returns False when `must_cover_history` has < 2 entries

**`test_passive_stripping.py`:**
- `R12` → stripped (resistor prefix + passive type)
- `RN1` → type lookup takes precedence over prefix check
- `U3` → not stripped
- `J1` touching power net → NOT auto_ok → goes to `needs_llm`
- `J5` with only signal nets → auto_ok
- `FB2` → stripped (ferrite bead prefix)

**`test_components_analyzed_validation.py`:**
- Empty + status=has_issue → `RETRY_EMPTY_COVERAGE`
- Empty + status=no_issues → `RETRY_EMPTY_COVERAGE`
  (intent: BOTH empty cases trigger retry — the distinction is only in logging)
  Assert downstream behavior: after retry also returns empty → added to `failed_agents`
- 2/15 covered + status=no_issues → `LOW_COVERAGE_CLEAN` warning, NOT retried
- 10/15 covered + status=no_issues → no warning
- `LOW_COVERAGE_CLEAN` result has `coverage_warning` field set

**`test_conflict_candidates.py` (NEW — covers the symmetric bug fix):**
```python
def test_symmetric_contradiction_detected():
    """rec_A has set_y term, rec_B has set_x term — symmetric case must be caught."""
    stripped = {
        "agent_A": {"recommendations": [
            {"target_component_or_net": "C1", "recommendation": "Add a pull-down resistor"}
        ]},
        "agent_B": {"recommendations": [
            {"target_component_or_net": "C1", "recommendation": "Pull-up required on this net"}
        ]},
    }
    se = StrategicEngineer(...)
    candidates = se._find_conflict_candidates(stripped)
    assert len(candidates) == 1
    assert candidates[0]["target"] == "C1"

def test_same_direction_not_flagged():
    """Two recs both recommending pull-ups are NOT a conflict."""
    stripped = {
        "agent_A": {"recommendations": [
            {"target_component_or_net": "C1", "recommendation": "Add pull-up to SDA"}
        ]},
        "agent_B": {"recommendations": [
            {"target_component_or_net": "C1", "recommendation": "Pull-up needed on SDA line"}
        ]},
    }
    se = StrategicEngineer(...)
    candidates = se._find_conflict_candidates(stripped)
    assert len(candidates) == 0

def test_no_candidates_skips_llm():
    """Empty candidates → conflict_report set without LLM call."""
    # Mock the LLM call and assert it is never invoked
    ...
```

### Integration Test: Structural Properties
```python
def test_structural_properties(run_output, parsed_board):
    cert = run_output["certification"]

    assert cert["status"] in ("approved", "approved_no_findings", "needs_revision")
    assert isinstance(cert["hallucinations"], list)
    assert isinstance(cert["must_cover"], list)
    assert isinstance(cert["feedback"], list)

    # No hallucinated refs in final cert
    all_refs = {c["reference"] for c in parsed_board["components"]}
    for h in cert["hallucinations"]:
        assert h["agent_name"] in run_output["all_real_agents"]

    # Feedback only references real agents
    for fb in cert["feedback"]:
        agent_in_fb = fb.split(":")[0].strip()
        assert agent_in_fb in set(run_output["all_real_agents"])

    # Every IC was analyzed or declared uncoverable
    ic_refs = {
        c["reference"] for c in parsed_board["components"]
        if c.get("component_type") in ("ic", "microcontroller", "regulator", "rf_ic")
    }
    covered     = set(run_output["coverage_summary"]["analyzed_refs"])
    uncoverable = set(cert.get("uncoverable", []))
    assert ic_refs.issubset(covered | uncoverable)

    # Iterations within bound
    assert run_output["iterations_completed"] <= MAX_ITERATIONS
```

### Canonical Test Boards

| Board | Purpose | Expected status |
|---|---|---|
| `simple_passives.kicad_pcb` | Passives only, no ICs | `approved_no_findings` |
| `known_bad_board.kicad_pcb` | Planted design errors (documented in boards/README.md) | `needs_revision` or `approved` with specific refs in issues |
| `single_ic_board.kicad_pcb` | 1 MCU + 5 passives | MCU always in `covered_refs` or `uncoverable` |
| Large complex board | Manual stress test only — not in CI | Run 3 times, check run_trace.jsonl |

**Board 2 assertions (planted errors):**
```python
for planted in PLANTED_ERRORS:  # defined in boards/README.md as structured list
    matching = [i for i in report.issues
                if planted.ref in i.get("component_or_net", "")]
    assert len(matching) > 0, f"Planted error at {planted.ref} not found"
    assert any(i["severity"] in ("high", "medium") for i in matching), \
        f"Planted error at {planted.ref} found but severity was 'low'"
```

### Minimum Test Suite Before Shipping
In priority order — stop only if completely out of time:
1. `test_parser_sanity.py` — non-negotiable, parser failures corrupt everything
2. `test_memory_layer_concurrency.py` — non-negotiable, race conditions are undebuggable in prod
3. Full pipeline structural tests on all 3 automated boards
4. `test_validator_context_builder.py` — new architecture's most critical pure-logic component
5. `test_rerun_routing.py` — governs iteration count and convergence

---

## Interface Summary

| Interface | From | To | Schema |
|---|---|---|---|
| `parsed_board.json` | `ParserAgent` | All downstream | + `parser_metadata` key (additive) |
| `run_dir` | `main.py` | All agents | `./runs/{board_name}/{run_id}/` |
| `iter_{n}/` snapshots | `main.py` | Debugging | Per-iteration subdirectory |
| `ValidatorContext` | `ValidatorContextBuilder.build()` | Micro-validators | New dataclass |
| `HallucinationResult` | `HallucinationChecker.run()` | `ValidatorPipeline` | New Pydantic model |
| `CompletenessResult` | `CompletenessChecker.run()` | `ValidatorPipeline` | New Pydantic model |
| `all_hallucinations` | Python merge in `ValidatorPipeline` | `CertificationInput` | `list[dict]` |
| `CertificationInput` | `ValidatorPipeline.run()` | `CertificationAgent.certify()` | Pydantic, token-guarded (warn 3k, assert 4k) |
| `safety_certification.json` | `ValidatorPipeline` | `main.py`, `ReportGenerator` | **Unchanged** + optional `approved_no_findings` |
| `decide_rerun()` return | `StrategicEngineer` | `main.py` | **Unchanged** |
| `must_cover_history` | `main.py` (maintained) | `SE._is_stuck()` | New memory key |
| `RunTracer.log()` | All LLM call sites | `run_trace.jsonl` | JSONL events |

---

## Explicitly Out of Scope (Deferred)

| Item | Reason deferred |
|---|---|
| MemoryLayer 5000-char cap | Known issue on large boards — separate fix |
| ReportGenerator context bloat | Same problem as old validator — separate fix |
| CrewAI removal / direct API calls | Large refactor, marginal immediate benefit |
| Multi-turn sequential architecture | Alternative design to evaluate after this ships |
| Board 3 (large complex) test automation | Too slow for CI — manual only |
| Exact cost accounting | Run summary has estimates; exact pricing deferred |
