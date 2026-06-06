# KiCAD Multi-Agent PCB Analysis System — Complete Notes

> Written for someone who knows nothing. Every concept explained from zero.

---

## TABLE OF CONTENTS

1. [What This System Does (Big Picture)](#1-what-this-system-does)
2. [Complete Workflow](#2-complete-workflow)
3. [What is CrewAI?](#3-what-is-crewai)
4. [What is Pydantic?](#4-what-is-pydantic)
5. [What is verbose / verbose=False?](#5-what-is-verbose)
6. [File-by-File Deep Explanation](#6-file-by-file-deep-explanation)
   - [main.py](#61-mainpy)
   - [logger_config.py](#62-logger_configpy)
   - [parser_agent.py](#63-parser_agentpy)
   - [planner_agent.py](#64-planner_agentpy)
   - [dynamic_agent_engine.py](#65-dynamic_agent_enginepy)
   - [strategic_engineer.py](#66-strategic_engineerpy)
   - [validator_agent.py](#67-validator_agentpy)
   - [report_generator.py](#68-report_generatorpy)
   - [utils.py](#69-utilspy)
7. [How Terminal Logs Work](#7-how-terminal-logs-work)
8. [How an Agent Reads Its Previous Output (Iteration Memory)](#8-how-an-agent-reads-its-previous-output)
9. [Does the Validator Know About Previous Iterations?](#9-does-the-validator-know-about-previous-iterations)
10. [How the Intelligence Loop Works](#10-how-the-intelligence-loop-works)
11. [What Files Get Saved &amp; Where](#11-what-files-get-saved--where)
12. [Common Interview Questions &amp; Answers](#12-common-interview-questions--answers)

---

## 1. What This System Does

This is a **multi-agent AI system** that automatically analyzes a KiCad PCB (Printed Circuit Board) design file and finds engineering problems in it.

**Analogy:** Imagine you build a circuit board layout and want to check if it has any problems — bad power connections, overheating components, signal interference, etc. Normally, a team of expert hardware engineers reviews the design manually. This system replaces that team with AI agents.

**Input:** A `.kicad_pcb` file (the board design file from KiCad, the free PCB design software)
**Output:** A professional Markdown report listing every issue found, its severity, how to fix it, and a QA certification (approved or needs revision)

---

## 2. Complete Workflow

```
User runs: python main.py my_board.kicad_pcb
                    │
                    ▼
         ┌──────────────────┐
         │  PHASE 1: PARSE  │  (parser_agent.py)
         │  No AI, no LLM   │  Reads .kicad_pcb file → JSON
         └────────┬─────────┘
                  │  parsed_board.json
                  ▼
         ┌──────────────────┐
         │  PHASE 2: PLAN   │  (planner_agent.py)
         │  AI (LLM) decides│  "What agents should we create?"
         │  which agents    │  
         │  to spawn        │  
         └────────┬─────────┘
                  │  agent_manifest.json
                  ▼
         ┌─────────────────────────────────────────────┐
         │   PHASE 3: INTELLIGENCE LOOP (main.py)       │
         │                                              │
         │  ┌─────────────────────────────────────┐    │
         │  │  Sub-Agents (dynamic_agent_engine.py)│    │
         │  │  Run in parallel, analyze PCB data   │    │
         │  │  e.g., power_agent, rf_agent, etc.   │    │
         │  └──────────────┬──────────────────────┘    │
         │                 │ agent reports              │
         │                 ▼                            │
         │  ┌──────────────────────────────────────┐   │
         │  │  Strategic Engineer (strategic_eng.py)│   │
         │  │  Aggregates all reports               │   │
         │  │  Finds conflicts between agents       │   │
         │  └──────────────┬───────────────────────┘   │
         │                 │ strategic_report.json      │
         │                 ▼                            │
         │  ┌──────────────────────────────────────┐   │
         │  │  QA Validator (validator_agent.py)    │   │
         │  │  Checks for hallucinations            │   │
         │  │  Checks missing analyses              │   │
         │  │  APPROVES or REJECTS                  │   │
         │  └──────────────┬───────────────────────┘   │
         │                 │                            │
         │     APPROVED? ──┼── YES → exit loop          │
         │                 │                            │
         │            NO (needs_revision)               │
         │   Strategic Engineer decides WHICH agents    │
         │   to re-run, with what corrections           │
         │   → go back to Sub-Agents (next iteration)   │
         │   (max 3 iterations by default)              │
         └────────┬────────────────────────────────────┘
                  │
                  ▼
         ┌──────────────────────┐
         │  PHASE 4: REPORT     │  (report_generator.py)
         │  AI writes final     │  pcb_analysis_report.md
         │  Markdown report     │
         └──────────────────────┘
```

---

## 3. What is CrewAI?

CrewAI is a Python **framework for building multi-agent AI applications**.

Think of it like this:

- An **Agent** = an AI worker with a specific role, goal, and backstory
- A **Task** = a specific job you give to an agent, with a description and expected output
- A **Crew** = a team of agents + their tasks, that runs together
- `crew.kickoff()` = start the crew, run the task, get the result

When you do `crew.kickoff()`, CrewAI sends the task description to the LLM (the AI model), gets back a response, and returns it as a `CrewOutput` object.

**Example from this code:**

```python
agent = Agent(role="PCB Expert", goal="Find power issues", backstory="...", llm=self.llm)
task  = Task(description="Analyze this PCB data: ...", agent=agent)
crew  = Crew(agents=[agent], tasks=[task])
result = crew.kickoff()
```

**`output_pydantic=AgentReport`** — This tells CrewAI: "after the LLM responds, parse its output into this Python data structure automatically."

---

## 4. What is Pydantic?

Pydantic is a Python library for **data validation using type hints**.

When the LLM returns text, we need it as a structured Python object (not just a raw string). Pydantic does that.

**Example from this code:**

```python
class AgentReport(BaseModel):
    agent_name: str
    status: Literal["issue_found", "no_issue"]
    severity: Literal["low", "medium", "high", "none"]
    issues: List[AgentIssue]
    recommendations: List[AgentRecommendation]
```

This means: "The LLM's JSON output MUST have these fields with these types. If it doesn't, raise an error."

`model_dump()` = convert Pydantic object → Python dict
`model_dump_json()` = convert Pydantic object → JSON string
`Field(description="...")` = tells the LLM what this field means (injected into the prompt automatically by CrewAI)

---

## 5. What is verbose?

`verbose` is a parameter on `Agent` and `Crew` objects that controls whether CrewAI **prints its internal progress to the terminal**.

- `verbose=True` → CrewAI prints things like:
  ```
  🤖 Agent: Power Analysis Expert
  ## Task: Analyze the power rails...
  ## Final Answer: {"status": "issue_found"...}
  ```
- `verbose=False` → CrewAI prints NOTHING (silent)

**Why is it `False` here?**
The project has its own **custom logging system** (`logger_config.py`) with colored output and structured formatting. If `verbose=True`, CrewAI would dump a lot of ugly box-drawing characters and emojis on top of the clean logs. So `verbose=False` silences CrewAI completely, and only our own `logger.info(...)` calls appear in the terminal.

In fact, there is also a **stdout filter** (`_CrewAIStdoutFilter`) that intercepts and drops any remaining print output from CrewAI — this is the "belt and suspenders" approach (two layers of silencing).

---

## 6. File-by-File Deep Explanation

---

### 6.1 `main.py`

This is the **entry point** — the file you run with `python main.py`.

#### Imports (lines 1-26)

```python
import os      # file paths, environment variables, directory creation
import re      # regular expressions (used to sanitize board name)
import sys     # access to command-line arguments (sys.argv)
import json    # read/write JSON files
import logging # Python's built-in logging system
from typing import Dict, List, Any  # type hints — says "this variable is a dict", etc.
from dotenv import load_dotenv      # reads .env file into environment variables
```

```python
from logger_config import (
    setup_logging, add_file_handler, phase_banner,
    iteration_banner, install_stdout_filter,
)
install_stdout_filter()
```

**WHY this is first:** CrewAI uses Python's `rich` library to render fancy console output. When CrewAI is imported, it captures `sys.stdout` (the terminal output stream). If we install our stdout filter AFTER CrewAI is imported, CrewAI has already grabbed the original stdout and our filter never intercepts CrewAI's output. So the filter must wrap stdout BEFORE `from crewai import ...` runs.

```python
from pydantic import BaseModel, Field
from crewai.flow.flow import Flow, start
```

`Flow` is CrewAI's orchestration class. It lets you define a sequence of steps as methods, with shared state between them.

```python
from parser_agent import ParserAgent
from planner_agent import PlannerAgent
from dynamic_agent_engine import DynamicAgentEngine
from strategic_engineer import StrategicEngineer
from validator_agent import ValidatorAgent
from report_generator import ReportGeneratorAgent
```

Import all the agent classes from their respective files.

#### Environment Setup (lines 28-42)

```python
load_dotenv(override=True)
```

Reads your `.env` file. `override=True` means `.env` values replace existing environment variables (not the other way around).

```python
os.environ["OPENAI_API_BASE"] = os.getenv("NVIDIA_API_BASE", "https://integrate.api.nvidia.com/v1")
os.environ["OPENAI_API_KEY"]  = os.getenv("NVIDIA_API_KEY", "")
```

**This is the LiteLLM routing trick.** This project uses NVIDIA NIM (NVIDIA's AI inference API) to run models like `meta/llama-3.3-70b-instruct`. But CrewAI uses LiteLLM under the hood, and LiteLLM uses an `openai/` prefix in the model name to know "send this to the OpenAI-compatible endpoint." So we point `OPENAI_API_BASE` to NVIDIA's endpoint. The model is never actually OpenAI — it's NVIDIA hosting a Llama model with an OpenAI-compatible API.

```python
MODEL          = os.getenv("MODEL",          "openai/meta/llama-3.3-70b-instruct")
MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS", "3"))
DEBUG_MODE     = os.getenv("DEBUG_MODE",     "true").lower() == "true"
```

Configuration from environment variables with defaults. `MAX_ITERATIONS=3` means the intelligence loop runs at most 3 times. `DEBUG_MODE=true` means detailed debug logs are shown.

```python
setup_logging(level=logging.DEBUG if DEBUG_MODE else logging.INFO)
logger = logging.getLogger("Main")
```

Initialize the logging system. `logging.getLogger("Main")` creates a logger named "Main" — this name appears in every log line so you know which module printed it.

#### `_save_iteration_snapshot` (lines 44-53)

```python
def _save_iteration_snapshot(run_dir, iteration, strategic_report, validator_result):
```

After each iteration, save a timestamped copy of:

- `strategic_report_iter1.json`, `strategic_report_iter2.json`, etc.
- `safety_certification_iter1.json`, `safety_certification_iter2.json`, etc.

These are **history files** — they're never overwritten, so you can see what changed between iterations.

#### `PCBAnalysisState` (lines 56-63)

```python
class PCBAnalysisState(BaseModel):
    iteration:                  int            = 0
    all_agent_results:          Dict[str, Any] = Field(default_factory=dict)
    stable_agents:              List[str]      = Field(default_factory=list)
    conflicts_history:          List[Any]      = Field(default_factory=list)
    validator_feedback_history: List[Any]      = Field(default_factory=list)
    known_critical_issues:      List[Any]      = Field(default_factory=list)
    failed_agents:              Dict[str, Any] = Field(default_factory=dict)
```

This is the **shared state** of the CrewAI Flow. Think of it as the system's memory that persists across all iterations of the loop.

| Field                          | What it stores                                                          |
| ------------------------------ | ----------------------------------------------------------------------- |
| `iteration`                  | Which iteration we're on (0, 1, 2...)                                   |
| `all_agent_results`          | Dict of `{agent_name: report_dict}` — latest result from every agent |
| `stable_agents`              | List of agent names the Strategic Engineer said "don't re-run"          |
| `conflicts_history`          | List of conflict reports from each iteration                            |
| `validator_feedback_history` | List of QA Validator results from each iteration                        |
| `known_critical_issues`      | Critical issues from the latest strategic report                        |
| `failed_agents`              | Agents that crashed (exception) — will be re-queued                    |

`Field(default_factory=dict)` — Pydantic needs `default_factory` for mutable defaults (list, dict). You can't write `= {}` directly in Pydantic — it would share the same dict across all instances.

#### `PCBAnalysisFlow` (lines 66-170)

```python
class PCBAnalysisFlow(Flow[PCBAnalysisState]):
```

This class inherits from `Flow` and is typed with `PCBAnalysisState`. The `[PCBAnalysisState]` generic parameter tells CrewAI "the state for this flow is of type PCBAnalysisState."

```python
def __init__(self, run_dir, parsed_data, manifest_path):
    super().__init__()
    self.engine       = DynamicAgentEngine(...)   # runs sub-agents
    self.orchestrator = StrategicEngineer(...)    # aggregates + conflict detection
    self.qa_officer   = ValidatorAgent(...)       # QA audit
```

Three main components are created here and stored as instance variables.

```python
@start()
def intelligence_loop(self):
```

`@start()` is a CrewAI decorator that marks this as the first method to run when `flow.kickoff()` is called.

```python
memory = self.state.model_dump()
```

**Key line.** `self.state` is the Pydantic state object. `.model_dump()` converts it to a plain Python dict. Why? Because we pass this dict around to all agents as "working memory," and dicts are easier to mutate than Pydantic objects. At the end of each iteration, changes are synced back to `self.state`.

```python
while validation_status != "approved" and memory["iteration"] < MAX_ITERATIONS:
```

The loop continues while: (1) validator hasn't approved yet AND (2) we haven't hit max iterations.

```python
if memory["iteration"] > 0 and validator_feedback:
```

On the first iteration (`iteration == 0`), we run ALL agents. From iteration 2 onwards, we ask the Strategic Engineer which agents to re-run.

```python
failed = list(memory.get("failed_agents", {}).keys())
if failed:
    memory["failed_agents"] = {}  # clear — they'll either succeed or fail again
```

If any agents crashed last iteration, forcibly re-queue them, then clear the list (they'll be added back if they crash again).

```python
rerun_plan           = self.orchestrator.decide_rerun(validator_feedback, memory)
agents_to_rerun      = rerun_plan.get("agents_to_rerun", [])
updated_instructions = rerun_plan.get("updated_instructions", {})
```

Strategic Engineer looks at validator feedback and decides: which agents failed? What specific corrections should each re-running agent follow?

```python
merged = list(set(agents_to_rerun) | set(failed))
```

Merge the strategic engineer's re-run list with the failed agents list (set union = no duplicates).

```python
self.engine.run(agents_to_rerun=agents_to_rerun, updated_instructions=updated_instructions,
                memory=memory, iteration=iter_num)
```

Run the sub-agents. If `agents_to_rerun` is `None` (first iteration), all agents run. If it's a list, only those agents run; others keep their previous results.

```python
strategic_report = self.orchestrator.aggregate_and_detect_conflicts(memory)
```

Strategic Engineer reads all agent results (from memory dict) and produces an aggregated report.

```python
memory["conflicts_history"].append(strategic_report.get("conflict_report", {}))
memory["known_critical_issues"] = strategic_report.get("aggregated_summary", {}).get("critical_issues", [])
```

Append this iteration's conflicts to history. Store critical issues so sub-agents can see them next iteration.

```python
validator_feedback = self.qa_officer.run(strategic_report, memory)
validation_status  = validator_feedback.get("status", "needs_revision")
```

Validator audits the strategic report. Gets back `"approved"` or `"needs_revision"`.

```python
_save_iteration_snapshot(self.run_dir, iter_num, strategic_report, validator_feedback)
memory["validator_feedback_history"].append(validator_feedback)
memory["iteration"] += 1
```

Save timestamped copies. Append validator result to history. Increment iteration counter.

```python
updated_state = PCBAnalysisState(**memory)
for field in updated_state.model_fields:
    setattr(self.state, field, getattr(updated_state, field))
```

Sync the modified memory dict BACK into the CrewAI Flow state. This is needed because CrewAI's Flow framework only officially persists `self.state`. We re-create a Pydantic object from the dict, then copy each field back.

#### `main()` function (lines 173-257)

```python
if len(sys.argv) > 1:
    sample_file = os.path.abspath(sys.argv[1])
else:
    raw = input("Path to .kicad_pcb file: ").strip().strip('"').strip("'")
    sample_file = os.path.abspath(raw)
```

Accept the PCB file path either as a command-line argument or via interactive prompt.

```python
board_name = re.sub(r"[^\w\-]", "_", pcb_filename.replace(".kicad_pcb", ""))
```

Sanitize the board name for use as a directory name. The regex `[^\w\-]` matches any character that is NOT (alphanumeric, underscore, or hyphen) and replaces it with `_`. Example: `"my board (v2).kicad_pcb"` → `"my_board__v2_"`.

```python
run_dir = os.path.join(base_dir, "runs", board_name)
os.makedirs(run_dir, exist_ok=True)
```

Create a folder like `runs/my_board/` where all output files for this run are saved. `exist_ok=True` = don't crash if folder already exists.

```python
add_file_handler(run_dir)
```

Now that we know `run_dir`, start writing logs to a file (`run_YYYYMMDD_HHMMSS.log`) in addition to the terminal.

```python
parser = ParserAgent(sample_file)
parser.parse()
```

Phase 1: parse the .kicad_pcb file deterministically (no AI).

```python
manifest_json = planner.generate_manifest()
```

Phase 2: AI decides which specialist agents to create for this specific board.

```python
flow         = PCBAnalysisFlow(run_dir=run_dir, parsed_data=parser.parsed_data, manifest_path=manifest_file)
final_status = flow.kickoff()
```

Phase 3: Start the intelligence loop.

```python
if not final_status or not isinstance(final_status, str):
    history      = flow.state.validator_feedback_history
    final_status = history[-1].get("status", "needs_revision") if history else "needs_revision"
```

Fallback: CrewAI Flows sometimes don't properly propagate the return value of the `@start()` method. If that happens, read the status directly from flow state.

```python
reporter    = ReportGeneratorAgent(run_dir=run_dir, model_name=MODEL, board_name=board_name)
report_path = reporter.run(qa_status=final_status, iterations_done=flow.state.iteration, max_iterations=MAX_ITERATIONS)
```

Phase 4: Generate the final human-readable Markdown report.

---

### 6.2 `logger_config.py`

This file sets up the **entire logging and terminal display system**.

#### stdout Filter (lines 30-70)

```python
_CREWAI_PRINT_PREFIXES = (
    "╭─", "╰─", "├─", "└─", "│", "╔", "╚", "║",
    "✅", "✨", "🚀", "🤖", "👍", "💬",
    "# Agent:", "## Task:", "## Final Answer:",
    "Flow started", "Flow Finished",
    "[crew output]",
)
```

These are the exact strings that CrewAI prints internally. We filter them out.

```python
class _CrewAIStdoutFilter:
    def write(self, text: str):
        if not self._is_crewai_noise(text):
            self._wrapped.write(text)
```

This is a **wrapper class** around `sys.stdout`. When anything calls `print(...)`, Python calls `sys.stdout.write(text)`. Our wrapper intercepts that call and drops it if the text matches a CrewAI prefix.

```python
def install_stdout_filter() -> None:
    if not isinstance(sys.stdout, _CrewAIStdoutFilter):
        sys.stdout = _CrewAIStdoutFilter(sys.stdout)
```

Replace the real stdout with our filtered version. The check prevents double-wrapping.

#### Color Maps (lines 73-90)

```python
LEVEL_COLORS = {
    "DEBUG":    Fore.CYAN,
    "INFO":     Fore.GREEN,
    "WARNING":  Fore.YELLOW,
    "ERROR":    Fore.RED + Style.BRIGHT,
    "CRITICAL": Back.RED + Fore.WHITE + Style.BRIGHT,
}
LOGGER_COLORS = {
    "Main":               Fore.WHITE    + Style.BRIGHT,
    "PlannerAgent":       Fore.MAGENTA  + Style.BRIGHT,
    "DynamicAgentEngine": Fore.CYAN     + Style.BRIGHT,
    "StrategicEngineer":  Fore.BLUE     + Style.BRIGHT,
    "ValidatorAgent":     Fore.YELLOW   + Style.BRIGHT,
    "ReportGenerator":    Fore.GREEN    + Style.BRIGHT,
}
```

Every log level gets a color, and every logger module gets its own color. This is why in the terminal you can see which module printed each line at a glance.

#### `ColoredFormatter.format()` (lines 92-118)

```python
def format(self, record: logging.LogRecord) -> str:
```

A `LogRecord` is Python's internal object representing one log message. It has fields like `record.levelname` ("DEBUG", "INFO", etc.), `record.name` (the logger name like "Main"), `record.getMessage()` (the actual message text), `record.created` (Unix timestamp).

```python
ts = datetime.fromtimestamp(record.created).strftime("%H:%M:%S.%f")[:-3]
return f"{Fore.LIGHTBLACK_EX}{ts}{Style.RESET_ALL} │ {level_str} │ {name_str} │ {msg_str}"
```

Every log line in the terminal looks like:

```
14:23:05.123 │ INFO     │ Main                   │ Parsed → 42 components
```

The `[:-3]` trims microseconds to milliseconds (6 digits → 3 digits).

#### `setup_logging()` (lines 130-175)

```python
for noisy in ["httpx", "httpcore", "crewai", "litellm", "openai", ...]:
    logging.getLogger(noisy).setLevel(logging.ERROR)
```

All these third-party libraries log lots of internal debug info. We raise their threshold to ERROR so only actual errors from them appear. Our code's loggers remain at DEBUG.

#### `phase_banner` and `iteration_banner`

```python
def phase_banner(phase_name, details=""):
    print(f"\n{Fore.BLUE + Style.BRIGHT}{'═'*60}")
    print(f"  {phase_name}  [{details}]")
    print(f"{'═'*60}{Style.RESET_ALL}\n")
```

These print big visual separators in the terminal. Uses `print()` directly (not `logging`) because we always want them to appear regardless of log level. They look like:

```
════════════════════════════════════════════════════════════
  PHASE 1 — PARSE  [Deterministic · No LLM · No CrewAI]
════════════════════════════════════════════════════════════
```

---

### 6.3 `parser_agent.py`

This is the **only agent that uses NO AI**. It's a deterministic code parser.

**What is a `.kicad_pcb` file?**
It's a text file written in a format called S-expressions (same as LISP syntax). It looks like:

```
(kicad_pcb
  (net 1 "GND")
  (net 2 "VCC")
  (module "Package_TO_SOT_SMD:SOT-23"
    (fp_text reference "U1" ...)
    (at 10.5 20.3 90)
  )
  (segment (start 10 20) (end 15 20) (width 0.25) (layer "F.Cu") (net 1))
)
```

**sexpdata** is a Python library that parses S-expressions into nested Python lists.

```python
class ParserAgent:
    def __init__(self, filepath):
        self.parsed_data = {
            "file_type": "kicad_pcb",
            "components": [],
            "nets": [],
            "tracks": [],
            "layers": []
        }
```

Initialize empty lists for each data type we'll extract.

#### `_get_symbol_value`

```python
def _get_symbol_value(self, item):
    if isinstance(item, sexpdata.Symbol):
        return item.value()
    return item
```

sexpdata represents `kicad_pcb` (a bare word) as a `Symbol` object, not a plain string. This helper extracts the string value from it.

#### `_parse_net`

```python
def _parse_net(self, item):
    # item = ['net', 1, 'GND']
    net_code = self._get_symbol_value(item[1])  # 1 (integer)
    net_name = self._get_symbol_value(item[2])  # 'GND' (string)
    self.parsed_data["nets"].append({"code": net_code, "name": net_name})
```

A "net" in PCB is an electrical connection name. GND, VCC, etc.

#### `_parse_module`

```python
# item = ['module', 'Package_SOT-23', ...]
footprint_name = item[1]  # the package name
# Loop through sub-items to find reference (U1), value (LDO), and position (at x y)
```

A "module" (or "footprint") is a component on the board. We extract its reference designator (U1, C3, R12), value (LM1117, 100nF), and location.

#### `_parse_track`

A "segment" is a copper trace on the board. We extract start/end coordinates, width, layer, and net.

#### `parse()` — Main function

```python
parsed_sexp = sexpdata.loads(content)
```

Parse the entire file into a nested Python list.

```python
if not isinstance(parsed_sexp, list) or self._get_symbol_value(parsed_sexp[0]) != 'kicad_pcb':
    raise ValueError("Invalid KiCad PCB file format")
```

Validate that the file starts with `(kicad_pcb ...)`.

```python
for item in parsed_sexp[1:]:
    head = self._get_symbol_value(item[0])
    if head == 'net':           self._parse_net(item)
    elif head in ('module', 'footprint'): self._parse_module(item)
    elif head in ('segment', 'track', 'via'): self._parse_track(item)
    elif head == 'layers':      self._parse_layers(item)
```

Walk through every top-level element and dispatch to the right handler.

---

### 6.4 `planner_agent.py`

This decides **which specialist AI agents to create** by looking at the actual board data.

#### `DynamicAgentDef` (Pydantic Schema)

```python
class DynamicAgentDef(BaseModel):
    agent_name: str                         # e.g., "power_integrity_agent"
    role: str                               # e.g., "Power Integrity Expert"
    goal: str                               # specific to THIS board's components
    required_context_chunks: List[str]      # which parts of parsed data to give this agent
    engineering_justification: str          # WHY this agent is needed
```

The LLM must return agents in this exact structure.

#### `_prune_data()`

```python
components = [{"ref": c.get("reference"), "value": c.get("value"), "footprint": c.get("footprint")} ...]
```

The full parsed data can be huge. We only send the planner the fields it needs: ref, value, footprint for components; code and name for nets. This reduces token usage.

`nets[:200]` — Cap to first 200 nets so we don't exceed the model's context window.

#### `generate_manifest()`

Creates a CrewAI Agent + Task and runs it. The task description includes the pruned board data and asks the LLM:

- "What are the real engineering risks here?"
- "What would a hardware engineer worry about?"
- "Create agents to investigate those specific concerns."

The output is saved as `agent_manifest.json`. Example manifest:

```json
{
  "dynamic_agents_to_spawn": [
    {
      "agent_name": "power_integrity_agent",
      "role": "Power Integrity Specialist",
      "goal": "Check if the CH340T USB-UART chip has proper decoupling capacitors on VCC...",
      "required_context_chunks": ["components", "power_nets"],
      "engineering_justification": "CH340T requires 100nF bypass cap close to VCC pin..."
    }
  ],
  "planning_rationale": "Main concerns: USB power integrity, crystal load capacitance..."
}
```

```python
for attempt in range(1, 4):
    try:
        result = crew_kickoff_with_retry(crew)
        ...
    except Exception as e:
        logger.warning(f"Manifest attempt {attempt}/3 failed: {e}")
```

Retry up to 3 times if the LLM returns malformed JSON.

---

### 6.5 `dynamic_agent_engine.py`

This is the **engine that runs all the specialist sub-agents**.

#### Constants

```python
MAX_CONCURRENT     = 3       # run 3 agents in parallel at once
CONTEXT_CHAR_LIMIT = 8000   # max chars of PCB data sent to any one agent
```

#### Pydantic Schemas (AgentIssue, AgentRecommendation, AgentReport)

These define the exact structure every sub-agent must return:

```python
class AgentIssue(BaseModel):
    issue:            str  # "Insufficient decoupling on VCC pin"
    component_or_net: str  # "U1" (must be EXACT ref, not "the chip")
    impact:           str  # "High-frequency noise on VCC, causes glitches"
```

The `Field(description=...)` text is included in the prompt sent to the LLM, guiding it on what to put in each field.

#### `_extract_context()` — What data to give each agent

```python
def _extract_context(self, context_chunks: List[str]) -> str:
```

Each agent was given a list of "context chunks" by the planner. This method resolves those chunk names to actual data:

| Chunk name         | What it extracts                                      |
| ------------------ | ----------------------------------------------------- |
| `"components"`   | All components from parsed_board.json                 |
| `"nets"`         | All nets                                              |
| `"power_nets"`   | Only nets with names containing VDD/GND/VCC/BATT/etc. |
| `"component_U1"` | Just the single component with reference=U1           |
| `"net_3"`        | Just the net with code=3                              |

```python
if len(text) > CONTEXT_CHAR_LIMIT:
    text = text[:CONTEXT_CHAR_LIMIT] + "\n... [truncated — focus on data shown]"
```

Hard cap to avoid overflowing the model's context window.

#### `_build_memory_context()` — HOW AN AGENT READS ITS PREVIOUS OUTPUT

```python
def _build_memory_context(self, agent_name: str, memory: dict) -> str:
    if memory.get("iteration", 0) == 0:
        return ""   # first iteration: no previous output exists
```

On iteration 1, nothing to remember. From iteration 2 onwards:

```python
prev = memory.get("all_agent_results", {}).get(agent_name)
if prev:
    prev_summary = {
        "status":          prev.get("status"),
        "severity":        prev.get("severity"),
        "issues":          prev.get("issues", [])[:5],
        "recommendations": prev.get("recommendations", [])[:5],
    }
    parts.append(
        f"YOUR PREVIOUS FINDINGS (iteration {memory['iteration']}):\n"
        + json.dumps(prev_summary, indent=2)
        + "\nDo NOT repeat these verbatim — add new depth, verify them, or escalate if needed."
    )
```

The agent's previous JSON output (from `memory["all_agent_results"][agent_name]`) is embedded directly in the task description text. The agent sees it as text inside its prompt, not as a special parameter. This is how **the agent reads what it said before**.

```python
last_fb = memory["validator_feedback_history"][-1]
must_cover = last_fb.get("must_cover", [])
if must_cover:
    parts.append("COMPONENTS THAT MUST BE ANALYZED — MANDATORY VALIDATOR DIRECTIVE:\n" + ...)
```

The validator said "these components MUST be covered." That directive is also injected into the prompt.

```python
feedbacks = last_fb.get("feedback", [])
relevant  = [f for f in feedbacks if agent_name in f]
```

Validator feedback lines that specifically name this agent (e.g., "power_agent: re-analyze U1...") are pulled out and injected. Generic feedback is also included if no specific feedback exists.

```python
if memory.get("known_critical_issues"):
    parts.append("CRITICAL ISSUES FROM OTHER AGENTS (cross-check for interactions):\n" ...)
```

The agent also sees critical issues that OTHER agents found — for cross-checking interactions.

The final memory block looks like this in the prompt:

```
── ITERATION MEMORY ──
YOUR PREVIOUS FINDINGS (iteration 1):
{"status": "issue_found", "severity": "high", "issues": [...]}
Do NOT repeat these verbatim — add new depth...

COMPONENTS THAT MUST BE ANALYZED — MANDATORY VALIDATOR DIRECTIVE:
C2, L4
If any of these fall within your engineering domain...

VALIDATOR FEEDBACK DIRECTED AT YOU — MUST ADDRESS:
  • power_agent: re-analyze U1 junction temperature at 150mA peak load

CRITICAL ISSUES FROM OTHER AGENTS:
  • [U1] Insufficient antenna keepout zone (rf_agent)
── END MEMORY ──
```

#### `_log_agent_findings()` — Why debug logs look so detailed

```python
lines = [f"[{agent_name}] ── FINDINGS ({'─'*30})"]
lines.append(f"[{agent_name}]   Status: {status} | Severity: {sev}")
...
for line in lines:
    logger.debug(line)
```

This is a "debug block" — when `DEBUG_MODE=true`, after each agent finishes, this prints a formatted summary of what that agent found. Because it uses `logger.debug()`, it only appears if debug mode is on.

#### `run()` — The main execution method

```python
with open(self.manifest_path, 'r', encoding='utf-8') as f:
    manifest = json.load(f)
```

Read the manifest (created by PlannerAgent) to know which agents to run.

```python
if agents_to_rerun is not None:
    targets = [a for a in all_agents if a.get("agent_name") in agents_to_rerun]
```

If we're in iteration 2+, only run agents in the re-run list. Others keep their previous results from memory.

```python
for batch_idx, batch_start in enumerate(range(0, len(targets), MAX_CONCURRENT)):
    batch = targets[batch_start : batch_start + MAX_CONCURRENT]
```

Split agents into batches of 3. If there are 7 agents: batch1=[a1,a2,a3], batch2=[a4,a5,a6], batch3=[a7].

#### Task description construction:

```python
task_desc = f"""You are a {role} in a safety-critical PCB analysis system.
...
GOAL: {goal}
PCB DATA:
{context}
{memory_ctx}{strategic_correction}
ANALYSIS RULES:
1. Every issue MUST cite an EXACT component reference...
...
Your agent_name field in the output must be exactly: {agent_name}"""
```

This is the full prompt sent to the LLM. It combines:

- The agent's role and goal (from manifest)
- The PCB data (from `_extract_context`)
- Memory from previous iteration (from `_build_memory_context`)
- Strategic engineer corrections (from `updated_instructions`)
- Hard analysis rules (always present)

#### ThreadPoolExecutor — Parallel execution

```python
with ThreadPoolExecutor(max_workers=MAX_CONCURRENT) as pool:
    for c_agent, c_task, agent_name in zip(crew_agents, crew_tasks, task_names):
        futures[pool.submit(_run_single_agent, c_agent, c_task, agent_name)] = agent_name
```

Submit all agents in the batch to a thread pool. They run in parallel (at the same time), not one by one. `ThreadPoolExecutor` manages threads automatically.

```python
for fut in as_completed(futures):
```

`as_completed` returns futures as they finish (not in submission order). We process results as soon as they're ready.

#### Result parsing fallbacks:

```python
if task_out.pydantic:
    result_dict = task_out.pydantic.model_dump()
else:
    raw = task_out.raw.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    ...
    try:
        result_dict = json.loads(raw)
    except json.JSONDecodeError:
        result_dict = ast.literal_eval(raw)
```

CrewAI normally parses into Pydantic automatically (`output_pydantic=AgentReport`). But sometimes the LLM wraps output in markdown code fences (` ```json ... ``` `). We strip those. If `json.loads` fails (LLM used Python single-quote dict syntax), `ast.literal_eval` handles it safely.

#### Failed agent tracking:

```python
except Exception as e:
    logger.error(f"  ✗ {agent_name} result processing failed: {e}")
    if memory is not None:
        memory.setdefault("failed_agents", {})[agent_name] = {"error": str(e), "iteration": iteration}
```

If an agent crashes, record it in `failed_agents`. The main loop will re-queue it next iteration.

---

### 6.6 `strategic_engineer.py`

Has TWO jobs:

1. `aggregate_and_detect_conflicts()` — After agents run, combine all findings and find contradictions
2. `decide_rerun()` — After validator rejects, decide which agents to re-run

#### `_gather_reports()` — Preferred in-memory data path

```python
if memory and memory.get("all_agent_results"):
    for agent_name, data in memory["all_agent_results"].items():
        combined[agent_name] = d
else:
    # disk fallback: read from agent_reports/*.json files
```

**Why prefer memory over disk?**
The memory dict always has the CURRENT state of every agent. Disk files have the same data but require file I/O. More importantly: stable agents (not re-run this iteration) have their old results in memory — we want those too. Reading only from disk would be complex (which file is newest?).

```python
if len(text) > REPORT_CHAR_LIMIT:
    text = text[:REPORT_CHAR_LIMIT] + "\n... [truncated]"
```

REPORT_CHAR_LIMIT = 22000 chars ≈ 5,500 tokens. The model's context window is finite.

#### `aggregate_and_detect_conflicts()`

The Strategic Engineer is given ALL agent reports and asked to:

1. Merge findings — if two agents found the same issue on U1, keep it once
2. Classify: critical / medium / low
3. Find 4 types of conflicts:
   - **logical_contradiction**: Agent A says "U1 is fine," Agent B says "U1 has critical issue"
   - **missing_implication**: Agent A found high power draw but Agent B ignored the thermal consequence
   - **solution_conflict**: "Add 10Ω resistor on VCC" vs "Remove resistor on VCC" (can't do both)
   - **scope_overlap**: Two agents analyzed the same component with different severities

#### `decide_rerun()`

Called ONLY when validator rejected. Given validator feedback and all agent reports:

```python
all_known = sorted(memory.get("all_agent_results", {}).keys())
```

Gets the list of all real agent names. The LLM is told "select ONLY from this list" to prevent hallucinating non-existent agents.

```python
must_cover_section = ""
if must_cover:
    must_cover_section = f"""
MANDATORY COVERAGE DIRECTIVE (from QA Validator):
Components that MUST be analyzed: {must_cover}
For each component: identify which available agent covers it, add to rerun list...
"""
```

Validator's `must_cover` list (components that were missed) is injected here so the Strategic Engineer assigns each to the right agent.

```python
invalid = rerun_set - all_known_set
if invalid:
    logger.warning(f"Strategic Engineer listed unknown agents (removing): {invalid}")
    rerun_set = rerun_set & all_known_set
```

Hard safety check: if the LLM hallucinated an agent name that doesn't exist, remove it. Intersection (`&`) keeps only valid names.

```python
memory["stable_agents"] = list(all_known_set - rerun_set)
```

Agents NOT selected for re-run are "stable" — they don't run again, their previous result persists.

---

### 6.7 `validator_agent.py`

The **Quality Assurance officer**. Audits everything against ground truth.

#### Constants

```python
MUST_COVER_THRESHOLD = 2
```

If more than 2 components MUST be covered but weren't, force status to `needs_revision` even if the LLM said `approved`. This is a **hard rule** that can't be overridden by the LLM.

#### `_get_ground_truth()`

```python
with open(self.ground_truth_file, 'r', encoding='utf-8') as f:
    data = json.load(f)
components = [{"ref": c.get("reference"), "value": c.get("value")} for c in data.get("components", [])[:100]]
```

Reads `parsed_board.json` (the deterministic parse result). This is the **authoritative truth** about what's actually on the board. The validator compares every component ref cited in agent reports against this list.

#### HOW VALIDATOR KNOWS ABOUT PREVIOUS ITERATIONS:

```python
if memory and memory.get("validator_feedback_history"):
    prev = memory["validator_feedback_history"]
    prior_ctx = (
        "\nPREVIOUS ITERATION FEEDBACK (verify each item was addressed — do not re-raise resolved items):\n"
        + json.dumps(
            [{"iter": i+1, "must_cover": f.get("must_cover", []), "feedback": f.get("feedback", [])}
             for i, f in enumerate(prev)],
            indent=2,
        ) + "\n"
    )
```

**Yes, the validator KNOWS about every previous iteration.** The entire history of `validator_feedback_history` (all previous QA results) is serialized to JSON and injected into the current validator's prompt. So if in iteration 1 the validator said "U3 must be analyzed," and in iteration 2 it was analyzed, the validator in iteration 3 sees this history and knows NOT to raise that same issue again.

#### The 4 Audit Tasks:

1. **Hallucination Check** — Every component ref/net name in the report is cross-checked against ground truth. If an agent said "U7" but there's no U7 on the board → hallucination.
2. **Completeness Check** — Every component in ground truth is checked: was it analyzed? Critical components (ICs, regulators, RF parts) that weren't analyzed → added to `must_cover`.
3. **Solution Conflict Check** — Would applying all recommendations simultaneously cause contradictions?
4. **System Judgement** — Overall: is this report safe to act on?

#### Hard threshold enforcement:

```python
must_cover = res_dict.get("must_cover", [])
if len(must_cover) > MUST_COVER_THRESHOLD:
    if res_dict.get("status") == "approved":
        logger.warning(f"QA: overriding 'approved' → 'needs_revision' (must_cover has {len(must_cover)} entries)")
        res_dict["status"] = "needs_revision"
```

Even if the LLM says "approved," if there are >2 critical uncovered components, we force it to `needs_revision`. **The code overrides the LLM's judgment here.**

---

### 6.8 `report_generator.py`

Generates the final professional Markdown report from all the raw JSON data.

#### `REPORT_PROMPT`

A 180-line prompt string defining the exact structure of the report:

- Executive Summary (4-6 sentences)
- Issues Found (sorted by severity, with exact component refs, impact, fix instructions)
- Verified — No Issues Found
- QA Certification Summary table
- Action Checklist (numbered, prioritized)
- Notes For Next Revision

**Key innovation:** The "Fixes This Too" field forces the LLM to think about causal relationships between issues (e.g., "fixing this placement also resolves the impedance issue because...").

#### `temperature=0.2`

```python
self.llm = LLM(model=model_name, temperature=0.2)
```

All other agents use `temperature=0.0` (fully deterministic). The report generator uses `0.2` because writing a readable report benefits from slight creative variation in sentence structure. Analysis must be deterministic; writing can be slightly flexible.

#### `_gather_agent_reports()`

```python
for fn in sorted(os.listdir(reports_dir)):
    if fn.endswith(".json") and "_iter" not in fn:
```

Read only the canonical (latest) agent reports, not the per-iteration copies. `_iter` in filename → skip.

#### Markdown fence stripping:

```python
if md_content.startswith("```"):
    lines = md_content.split("\n")
    md_content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
```

LLMs sometimes wrap their Markdown output in ` ```markdown ... ``` `. Strip those fences so the file contains clean Markdown.

---

### 6.9 `utils.py`

One function: retry wrapper for rate limit errors.

```python
_RATE_LIMIT_PHRASES = ("rate_limit_exceeded", "RateLimitError", "Rate limit reached", "tokens per minute", ...)
```

When NVIDIA NIM is overloaded, the API returns an error containing one of these phrases.

```python
def crew_kickoff_with_retry(crew, max_retries=5, base_wait=15.0):
    wait = base_wait
    for attempt in range(1, max_retries + 1):
        try:
            return crew.kickoff()
        except Exception as exc:
            if any(p in str(exc) for p in _RATE_LIMIT_PHRASES) and attempt < max_retries:
                logger.warning(f"Rate limit hit — waiting {wait:.0f}s...")
                time.sleep(wait)
                wait = min(wait * 2, 120.0)   # exponential back-off, max 2 min
            else:
                raise   # non-rate-limit error: re-raise immediately
```

**Exponential back-off:**

- Attempt 1 fails → wait 15s
- Attempt 2 fails → wait 30s
- Attempt 3 fails → wait 60s
- Attempt 4 fails → wait 120s (capped)
- Attempt 5 fails → raise the error

**Why raise for non-rate-limit errors?** If the error is "invalid JSON" or "authentication failed," waiting won't fix it. Only rate limits are worth retrying.

---

## 7. How Terminal Logs Work

Every log line has 4 parts separated by `│`:

```
14:23:05.123 │ INFO     │ DynamicAgentEngine    │   ✓ power_agent | HIGH | 2 issue(s)
     [1]           [2]          [3]                          [4]
```

1. Timestamp (HH:MM:SS.milliseconds)
2. Log level (DEBUG/INFO/WARNING/ERROR) — colored by severity
3. Module name — each module has its own color
4. Message — keywords like `✓`, `✗`, `approved`, `needs_revision` are auto-colored

**Where does a specific log line come from?**Every Python file has: `logger = logging.getLogger("ModuleName")`. Then calls like `logger.info("text")`, `logger.debug("text")`, `logger.warning("text")`.

- `logger.debug(...)` — only shows if `DEBUG_MODE=true`
- `logger.info(...)` — always shows
- `logger.warning(...)` — always shows
- `logger.error(...)` — always shows

The `[SE]` prefix in strategic engineer debug messages is manual convention, not a logging feature. Example: `logger.debug("[SE] ── AGGREGATED FINDINGS...")`. The "SE" stands for Strategic Engineer.

**Phase banners and iteration banners** use `print()` directly (bypassing the logger) because:

1. They should always appear, regardless of log level
2. They're visual delimiters, not log messages

---

## 8. How an Agent Reads Its Previous Output

**Short answer:** The agent's previous JSON output is embedded as TEXT in the new task description string. The agent reads it as part of its prompt.

**Detailed flow:**

1. After iteration 1, `power_agent` produces a result dict. It gets stored in:
   `memory["all_agent_results"]["power_agent"] = {status, severity, issues, recommendations, ...}`
2. In iteration 2, before building `power_agent`'s task, `_build_memory_context("power_agent", memory)` is called.
3. It looks up `memory["all_agent_results"]["power_agent"]` — finds the iteration 1 result.
4. Serializes it to JSON string.
5. Prepends the string: `"YOUR PREVIOUS FINDINGS (iteration 1):\n{json}\nDo NOT repeat these verbatim..."`
6. This string is appended to `task_desc` (the full prompt sent to the LLM).
7. The LLM reads its own previous output as text in its prompt and can reference, update, or escalate those findings.

**There is no vector database, no special memory mechanism.** It's plain text injection into the prompt. Simple and effective.

---

## 9. Does the Validator Know About Previous Iterations?

**YES, completely.** The validator receives `memory` as a parameter, and builds `prior_ctx` from:

```python
memory["validator_feedback_history"]
```

This is a list of ALL previous validator outputs. It's serialized as JSON and injected into the validator's prompt as:

```
PREVIOUS ITERATION FEEDBACK (verify each item was addressed — do not re-raise resolved items):
[
  {"iter": 1, "must_cover": ["C2", "L4"], "feedback": ["power_agent: re-analyze U1..."]}
]
```

**Why this matters:**

- In iteration 1, validator says "C2 must be analyzed."
- In iteration 2, agents analyze C2. Validator SEES iteration 1's history and checks: "Was C2 analyzed this time? Yes → don't raise it again."
- Prevents the validator from being stuck in a loop raising the same issue forever.

The validator also receives the full `strategic_report` (aggregated current-iteration findings) and the `ground_truth` (parsed board data). So it has:

- Ground truth (what's actually on the board)
- Current iteration findings (what agents found this iteration)
- Full history (what was raised in all previous iterations)

---

## 10. How the Intelligence Loop Works

```
Iteration 1:
  - ALL agents run (agents_to_rerun=None)
  - Strategic Engineer aggregates → strategic_report
  - Validator audits → needs_revision
  - Validator sets must_cover = ["C2", "L4"] (missed components)
  - Validator sets feedback = ["power_agent: check U1 temperature"]

Iteration 2:
  - Strategic Engineer sees validator feedback
  - Decides: rerun power_agent (it has the U1 temperature issue)
  - Decides: rerun connectivity_agent (it can cover C2, L4)
  - power_agent and connectivity_agent re-run
    - They receive memory context with their previous findings
    - They receive validator feedback as mandatory instructions
  - Other agents (e.g., rf_agent) are STABLE: their iteration 1 results persist in memory
  - Strategic Engineer aggregates again (all agents' LATEST results)
  - Validator audits → approved (all components now covered, no hallucinations)

Loop exits. Report generated.
```

**Key insight:** Stable agents contribute their previous results to the aggregation even in iteration 2. The Strategic Engineer reads from `memory["all_agent_results"]` which has the latest result for EVERY agent (re-run agents have new results, stable agents have their iteration 1 results).

---

## 11. What Files Get Saved & Where

```
runs/
└── my_board/
    ├── parsed_board.json              # Phase 1 output: all components, nets, tracks, layers
    ├── agent_manifest.json            # Phase 2 output: which agents to spawn
    ├── run_20241201_143022.log        # Full log file (all log levels, no color)
    ├── agent_reports/
    │   ├── power_agent.json           # Latest result from power_agent (overwritten each iter)
    │   ├── power_agent_iter1.json     # Iteration 1 result (never overwritten)
    │   ├── power_agent_iter2.json     # Iteration 2 result (never overwritten)
    │   ├── rf_agent.json              # Latest rf_agent result
    │   └── ...
    ├── strategic_report.json          # Latest strategic report (overwritten)
    ├── strategic_report_iter1.json    # Iter 1 strategic report (never overwritten)
    ├── strategic_report_iter2.json    # Iter 2 strategic report
    ├── safety_certification.json      # Latest validator result (overwritten)
    ├── safety_certification_iter1.json# Iter 1 validator result (never overwritten)
    └── pcb_analysis_report.md         # Final human-readable report
```

---

## 12. Common Interview Questions & Answers

**Q: What is the overall architecture?**
A: Three-phase pipeline. Phase 1: deterministic KiCad parser (no AI). Phase 2: LLM-based planner that dynamically decides which specialist agents to spawn. Phase 3: iterative intelligence loop where sub-agents analyze in parallel, a Strategic Engineer aggregates findings and detects conflicts, and a QA Validator audits against ground truth. Loop continues until approved or max iterations. Phase 4: LLM writes a professional Markdown report.

**Q: What framework is used?**
A: CrewAI for building agents (Agent, Task, Crew, LLM). CrewAI Flow for the orchestration loop. LiteLLM (via CrewAI) for API calls. NVIDIA NIM as the model provider (llama-3.3-70b-instruct). Pydantic for structured output validation.

**Q: How does an agent know what it found in the previous iteration?**
A: Its previous JSON output (stored in `memory["all_agent_results"][agent_name]`) is serialized to a string and embedded in the new task description. The agent reads it as plain text in its prompt.

**Q: How does the validator know what was checked in previous iterations?**
A: The full `validator_feedback_history` list (all past validator outputs) is serialized to JSON and injected into the current validator's prompt as a "previous iteration feedback" section.

**Q: Why verbose=False?**
A: The project uses a custom colored logging system. verbose=True would print CrewAI's internal box-drawing characters and emojis on top of the clean logs. Additionally, a stdout filter (`_CrewAIStdoutFilter`) intercepts and drops remaining CrewAI print output.

**Q: What is the stdout filter and why is it installed before crewai import?**
A: `_CrewAIStdoutFilter` wraps `sys.stdout` and silently drops lines starting with CrewAI's UI characters (╭─, ✅, 🚀, etc.). It must be installed before `import crewai` because CrewAI's Rich Console captures `sys.stdout` at import time. If we install the filter after CrewAI is imported, CrewAI has already captured the original stdout and our filter is bypassed.

**Q: What happens if an agent crashes (exception)?**
A: It's recorded in `memory["failed_agents"]`. At the start of the next iteration, failed agents are forcibly re-queued before the Strategic Engineer plans re-runs. This ensures crashes don't silently drop analysis coverage.

**Q: What is the `must_cover` list?**
A: After the validator's completeness check, it identifies components that were NOT analyzed by any agent AND pose real engineering risk (IC, regulator, RF part, crystal, sensor). These are added to `must_cover`. If `len(must_cover) > MUST_COVER_THRESHOLD (2)`, the validator forces `needs_revision`. The Strategic Engineer then assigns these components to the appropriate agents for the next iteration.

**Q: How are agents run in parallel?**
A: Python's `ThreadPoolExecutor` with `max_workers=3`. Each agent runs as a separate thread. `as_completed(futures)` processes results as they finish. Agents are batched into groups of 3 to avoid overwhelming the API rate limits.

**Q: What is exponential back-off in utils.py?**
A: When the API returns a rate limit error, wait before retrying. Start at 15 seconds, double each time (15 → 30 → 60 → 120 seconds). Cap at 120s. Try max 5 times. Immediately re-raise non-rate-limit errors.

**Q: What is `PCBAnalysisState` and why is `model_dump()` used?**
A: `PCBAnalysisState` is a Pydantic model representing the shared state of the CrewAI Flow. `model_dump()` converts it to a plain Python dict that's easier to pass around and mutate. At the end of each iteration, the modified dict is synced back to `self.state` by reconstructing a Pydantic object from it.

**Q: What is the `CONTEXT_CHAR_LIMIT` and why?**
A: 8000 characters (~2000 tokens). The model llama-3.3-70b has a finite context window. If we send too much PCB data, the model's prompt overflows and it gets confused or returns errors. Each agent only gets the specific data it needs (its `required_context_chunks`), not the entire board.

**Q: How does `_is_crewai_noise()` work?**
A: It strips leading/trailing whitespace from each line and checks if it starts with any string in `_CREWAI_PRINT_PREFIXES`. Empty lines (after stripping) are NOT filtered — we want blank lines to pass through. Only CrewAI's specific UI characters are filtered.

**Q: What is `Literal["issue_found", "no_issue"]` in Pydantic?**
A: It restricts the field to only those exact string values. If the LLM returns any other string, Pydantic raises a validation error. This ensures our code never has to handle unexpected statuses.

**Q: What is `Field(default_factory=dict)` vs `= {}`?**
A: In Pydantic, you can't use mutable defaults directly (`= {}` or `= []`) because all instances would share the same object. `default_factory=dict` tells Pydantic to create a NEW empty dict for each instance.

---

*These notes cover every file and major concept in the KiCAD Multi-Agent PCB Analysis System.*
