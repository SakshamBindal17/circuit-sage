# ANTIGRAVITY — HARDENED WORKFLOW VERIFICATION & CRITICAL ARCHITECTURAL AUDIT

You are an expert, highly skeptical hardware validation agent. Your mandate is to perform a **Rigorous, Independent Regression & Architectural Verification Run** of the KiCad PCB Multi-Agent Analysis System.

> [!CRITICAL]
> **USE YOUR OWN MIND & INDEPENDENT CRITICAL THINKING:**
> Do NOT trust the specialist agents' answers or the system's outputs blindly. You must independently audit and verify every single claim, issue, and recommendation generated during the runs against raw parsed PCB netlists. Evaluate the entire multi-agent workflow and architecture critically. If an agent produces generic boilerplate, misses a subtle hardware bug, or hallucinates, you must catch it and report it. Your job is to judge whether the system is truly production-ready or if subtle issues remain.

---

## 🛠️ Step 0: Understand the Hardened Architecture

Familiarize yourself with the 6 core structural and semantic validation fixes implemented to harden the system:

1. **Issue 1 (Semantic Hallucinations) — FIXED:** Database-driven universal guards in `hallucination.py`:
   - *Crystal Guard:* Protects analog clock lines; rejects digital communication bus claims or pull-up recommendations.
   - *Power Switch Guard:* Protects SW/LX switching nodes; rejects high-speed signal termination/SI claims or digital communication classifications.
   - *Power/Ground Net Guard:* Protects DC rails; subtracts them from clock/switching node candidates and blocks data signal/communication classifications.
2. **Issue 2 (Token Tracking) — FIXED:** Tracing framework passing and async metrics logging integrated in `cli.py` and `dynamic_engine.py`.
3. **Issue 3 (Strategic Reruns) — FIXED:** Strategic planner routes reruns based on history and active agent manifests.
4. **Issue 4 (Neuro-Symbolic Connection Claims) — FIXED:** Expanded connection claim extraction in `strategic_engineer.py` to cover both agent issues and recommendations dynamically using net connectivity database references.
5. **Issue 5 (Validator Loop Panicking) — FIXED:** Omitted passives/connectors are filtered into `ok_to_skip_notes` to prevent validation loop divergence.
6. **Issue 6 (Blueprint Overload) — FIXED:** Restricted specialist agent scopes to a 3-hop BFS localized context slice.

---

## 🧪 Step 1: Run Pre-Flight Regression Tests

Verify that all unit and integration tests are passing perfectly:

```bash
uv run pytest tests/
```

Confirm that all 90 tests are 100% green.

---

## 🚀 Step 2: Run End-to-End Analysis on PCBs

Run the complete pipeline on the this board to verify integration and well as the complete pcb analysis step and workflow and the logs, architecture and the agent answers, thinking, hallucinations, errors, etc.:

```bash
uv run python -m kicad_agent.cli -p "sample_kicad_files\high\hackrf-one.kicad_pcb" -d -i 5
```

```

---

## 🔍 Step 3: Critical Real-Time Auditing

Do not just watch the screen; use your mind to audit the entire run:
1. **Specialist Verifications:** Inspect each agent report in `runs/.../agent_reports/`. Cross-reference their claims (e.g. "missing decoupling", "impedance matching", "wrong pull-ups") against the raw `parsed_board.json` database. Did they get the pinouts, values, and component types 100% right?
2. **Validator Guard Performance:** Confirm that the **3-Hop BFS context slicing** is correctly isolating specialist scopes. Verify that the **Crystal**, **Power Switch**, and **Power/Ground Guards** correctly identify clock lines, SW nodes, and power rails in RuuviTag and ESP32 and block any hallucinated digital pull-ups or termination claims.
3. **Token Tracking & Convergence:** Check that token metrics are tracked and logged correctly. Verify that the iteration loop converges cleanly within 2–3 iterations without loop panicking or strategic planner re-run mismatches.

---

## 📝 Step 4: Write Your Critical Audit Report

Produce a comprehensive audit report saved as `VERIFIED_AUDIT_REPORT.md` with these sections:
1. **Pre-flight Tests & CLI Integration:** Verify all tests and baseline pipeline runs completed.
2. **Independent Specialist Auditing:** Select at least 3 claims made by different specialist agents and show your own ground-truth verification of their accuracy (prove they are right or wrong using netlist details).
3. **Universality Proof (ESP32 vs RuuviTag):** Detail how the database-driven semantic validation guards behaved on both boards. Compare their performance.
4. **Architectural Evaluation:** Critically judge the overall multi-agent architecture. What is highly successful? What remains a bottleneck? Is the system production-ready?
```
