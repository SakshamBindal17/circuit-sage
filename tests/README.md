# Tests

## Structure

```
tests/
├── unit/                          # Pure-logic tests, no LLM calls, no file I/O (except tmp_path)
│   ├── test_parser_sanity.py          — ParserAgent metadata + 5 sanity checks
│   ├── test_memory_layer_concurrency.py — MemoryLayer thread safety + persistence key
│   ├── test_validator_context_builder.py — ValidatorContextBuilder pure-logic
│   ├── test_rerun_routing.py          — StrategicEngineer._route_reruns_python + _is_stuck
│   ├── test_passive_stripping.py      — CompletenessChecker deterministic classification
│   ├── test_components_analyzed_validation.py — DynamicAgentEngine coverage rules
│   └── test_conflict_candidates.py   — _find_conflict_candidates symmetric bug fix
│
├── integration/                   # Structural tests using real parsers + mocked LLMs
│   ├── conftest.py                    — Shared fixtures
│   └── test_pipeline_structural.py   — End-to-end property invariants
│
└── boards/                        # Synthetic KiCad PCB fixtures
    ├── simple_passives.kicad_pcb     — Passives only, valid power nets
    ├── single_ic_board.kicad_pcb     — MCU + decoupling, high confidence
    ├── known_bad_board.kicad_pcb     — IC with no power nets, triggers low confidence
    └── README.md
```

## Running

```bash
# All tests
pytest tests/

# Unit only (fast, no file I/O)
pytest tests/unit/

# Integration (parses real board files)
pytest tests/integration/

# Single file
pytest tests/unit/test_parser_sanity.py -v
```

## Design Constraints

- **No real LLM calls** in any test. LLM objects are always `MagicMock()`.
- **No network access** in any test.
- **Board files are synthetic** — they test parser properties, not real design rules.
- Unit tests must pass with no external dependencies beyond stdlib + pytest.
