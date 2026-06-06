"""
ReportGeneratorAgent — Hybrid (Deterministic + LLM) Markdown report generator.

Architecture:
  Pass 1 (Deterministic): Python assembles all structured data (tables, metrics, checklists)
  Pass 2 (LLM):           Agent generates narrative sections (executive summary, risk, commentary)
  Pass 3 (Merge):         Combines deterministic data + LLM narrative into a single professional report.

Graceful fallback: if the LLM call fails the report falls back to deterministic-only rendering.
"""
import os
import json
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, List, Any
from collections import defaultdict

from crewai import Agent, Task, Crew, LLM

from kicad_agent.utils.crew_helpers import crew_kickoff_with_retry
from kicad_agent.utils.text import parse_raw_output

logger = logging.getLogger("ReportGenerator")


class ReportGeneratorAgent:
    def __init__(self, run_dir: str, model_name: str, board_name: str):
        self.run_dir    = run_dir
        self.board_name = board_name
        self.model_name = model_name
        self.llm        = LLM(model=model_name, temperature=0.2)

    # ── Public entry point ────────────────────────────────────────────────────

    def run(self, qa_status: str, iterations_done: int, max_iterations: int) -> Optional[str]:
        """Generate the hybrid PCB audit report."""
        logger.info("ReportGeneratorAgent: assembling report data...")
        try:
            # Pass 1: deterministic data assembly
            data = self._assemble_report_data(qa_status, iterations_done, max_iterations)

            # Pass 2: LLM narrative generation (with fallback)
            narratives = self._generate_narratives(data)

            # Pass 3: merge into final report
            report_text = self._render_final_report(data, narratives)

            report_file = os.path.join(self.run_dir, "pcb_analysis_report.md")
            with open(report_file, "w", encoding="utf-8") as f:
                f.write(report_text)
            logger.info("Hybrid report rendered successfully.")
            return report_file
        except Exception as e:
            logger.error(f"Failed to render report: {e}")
            return None

    # ── Pass 1: Deterministic Data Assembly ───────────────────────────────────

    def _assemble_report_data(self, qa_status: str, iterations_done: int,
                              max_iterations: int) -> Dict[str, Any]:
        """Gather all raw data needed for both deterministic sections and LLM context."""
        cert = self._load_json("safety_certification.json")
        ledger = cert.get("finding_ledger", {})
        accepted = ledger.get("accepted", [])
        rejected = ledger.get("rejected", [])
        prescan = self._load_json("deterministic_findings.json")
        board_overview = self._board_overview()
        run_summary = self._load_json("run_summary.json")

        # Group findings by severity
        findings_by_severity = defaultdict(list)
        for f in accepted:
            sev = f.get("severity", "low").lower()
            findings_by_severity[sev].append(f)

        # Compute risk level
        risk_level = self._risk_level(accepted, cert)

        # Deduplicated actions
        deduped_actions = self._dedup_actions(accepted)

        # Analysis metrics
        metrics = self._analysis_metrics(cert, iterations_done, max_iterations, run_summary)

        return {
            "qa_status":           qa_status,
            "iterations_done":     iterations_done,
            "max_iterations":      max_iterations,
            "board_overview":      board_overview,
            "accepted":            accepted,
            "rejected":            rejected,
            "findings_by_severity": dict(findings_by_severity),
            "risk_level":          risk_level,
            "blockers":            cert.get("approval_blockers", []),
            "hallucinations":      cert.get("hallucinations", []),
            "missing_checks":      cert.get("missing_checks", []),
            "must_cover":          cert.get("must_cover", []),
            "conflicts":           cert.get("conflicts", []),
            "deduped_actions":     deduped_actions,
            "prescan":             prescan,
            "metrics":             metrics,
            "run_summary":         run_summary,
        }

    def _board_overview(self) -> Dict[str, Any]:
        """Parse parsed_board.json for component breakdown by type."""
        parsed = self._load_json("parsed_board.json")
        components = parsed.get("components", [])
        nets = parsed.get("nets", [])
        meta = parsed.get("parser_metadata", {})

        # Group components by type
        type_counts = defaultdict(int)
        named_components = []
        for comp in components:
            ctype = comp.get("component_type", "unknown")
            type_counts[ctype] += 1
            ref = comp.get("reference", "")
            if ref and not ref.startswith("G") and not ref.endswith("***"):
                named_components.append(ref)

        return {
            "total_components":  meta.get("parsed_component_count", len(components)),
            "total_nets":        len(nets),
            "total_tracks":      len(parsed.get("tracks", [])),
            "total_layers":      len(parsed.get("layers", [])),
            "type_breakdown":    dict(type_counts),
            "named_components":  len(named_components),
        }

    def _risk_level(self, accepted: List[dict], cert: dict) -> str:
        """Compute overall risk level from finding severities and QA status."""
        high_count = sum(1 for f in accepted if f.get("severity", "").lower() == "high")
        med_count = sum(1 for f in accepted if f.get("severity", "").lower() == "medium")
        hallucination_count = len(cert.get("hallucinations", []))

        if high_count > 0 or hallucination_count > 2:
            return "HIGH"
        elif med_count > 0 or hallucination_count > 0:
            return "MEDIUM"
        elif accepted:
            return "LOW"
        else:
            return "CLEAN"

    def _dedup_actions(self, accepted: List[dict]) -> List[Dict[str, str]]:
        """Deduplicate action checklist items — merge identical recommendations."""
        seen = {}
        for finding in accepted:
            for rec in finding.get("recommendations", []):
                if not rec:
                    continue
                rec_lower = rec.strip().lower()
                if rec_lower not in seen:
                    seen[rec_lower] = {
                        "recommendation": rec.strip(),
                        "components":     [finding.get("component_or_net", "")],
                        "severity":       finding.get("severity", "low"),
                    }
                else:
                    comp = finding.get("component_or_net", "")
                    if comp not in seen[rec_lower]["components"]:
                        seen[rec_lower]["components"].append(comp)
        return list(seen.values())

    def _analysis_metrics(self, cert: dict, iterations_done: int,
                          max_iterations: int, run_summary: dict) -> Dict[str, Any]:
        """Compute analysis quality metrics from run data."""
        # Count unique agents from run trace
        agents_used = set()
        trace_path = os.path.join(self.run_dir, "run_trace.jsonl")
        if os.path.exists(trace_path):
            try:
                with open(trace_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line:
                            entry = json.loads(line)
                            agents_used.add(entry.get("agent_name", ""))
            except Exception:
                pass

        ledger = cert.get("finding_ledger", {})
        accepted = ledger.get("accepted", [])
        rejected = ledger.get("rejected", [])
        hallucinations = cert.get("hallucinations", [])

        total_findings = len(accepted) + len(rejected)
        hallucination_rate = (
            f"{len(hallucinations)}/{total_findings}"
            if total_findings > 0
            else "0/0"
        )

        return {
            "agents_deployed":    len(agents_used),
            "agent_names":        sorted(agents_used),
            "total_findings":     total_findings,
            "accepted_findings":  len(accepted),
            "rejected_findings":  len(rejected),
            "hallucination_count": len(hallucinations),
            "hallucination_rate": hallucination_rate,
            "iterations_used":    iterations_done,
            "max_iterations":     max_iterations,
            "convergence":        "yes" if iterations_done < max_iterations else "no",
        }

    # ── Pass 2: LLM Narrative Generation ─────────────────────────────────────

    def _generate_narratives(self, data: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """Use an LLM agent to generate narrative report sections.

        Returns a dict with keys: executive_summary, risk_assessment,
        engineering_commentary, conclusion.  Returns None on failure (fallback).
        """
        try:
            # Build compact context for the LLM (don't send raw board data)
            context = {
                "board_name":     self.board_name,
                "qa_status":      data["qa_status"],
                "risk_level":     data["risk_level"],
                "board_overview":  data["board_overview"],
                "metrics":        data["metrics"],
                "blockers":       data["blockers"],
                "findings_by_severity": {
                    sev: [
                        {
                            "component": f.get("component_or_net", ""),
                            "description": f.get("description", ""),
                            "impact": f.get("impact", ""),
                            "source_agent": f.get("source_agent", ""),
                        }
                        for f in findings
                    ]
                    for sev, findings in data["findings_by_severity"].items()
                },
                "hallucination_count": data["metrics"]["hallucination_count"],
                "excluded_count":      data["metrics"]["rejected_findings"],
                "prescan_summary": {
                    "single_pin_nets":    len(data["prescan"].get("single_pin_nets", [])),
                    "decoupling_issues":  len(data["prescan"].get("decoupling_issues", [])),
                    "unconnected_pins":   len(data["prescan"].get("unconnected_pins", [])),
                },
            }

            agent = Agent(
                role="Senior PCB Engineering Report Writer",
                goal=(
                    "Write professional narrative sections for a PCB design audit report. "
                    "Your writing should be precise, authoritative, and actionable — "
                    "suitable for a professional engineering review board."
                ),
                backstory=(
                    "You are a Senior PCB Design Engineer who has reviewed hundreds of circuit boards. "
                    "You write clear, concise engineering reports that help teams prioritize and fix issues. "
                    "You understand the difference between critical design flaws and minor optimizations. "
                    "You never exaggerate risks, but you never downplay genuine safety concerns either."
                ),
                llm=self.llm,
                verbose=False,
            )

            task = Task(
                description=f"""Write narrative sections for a PCB design audit report.

ANALYSIS DATA:
{json.dumps(context, indent=2)}

GENERATE THE FOLLOWING SECTIONS as a JSON object with these exact keys:

1. "executive_summary": A professional 3-5 sentence executive summary that:
   - States the board name and overall health assessment
   - Highlights the most critical findings (if any)
   - Mentions the number of validated findings vs excluded
   - Gives a clear bottom-line recommendation (proceed / address issues / redesign)

2. "risk_assessment": A 2-4 sentence risk assessment that:
   - States the overall risk level ({data["risk_level"]}) with engineering justification
   - Identifies any systemic patterns across findings (e.g., recurring decoupling issues)
   - Mentions any limitations of the analysis (hallucinations excluded, coverage gaps)

3. "engineering_commentary": A 2-4 sentence technical commentary that:
   - Explains the most important engineering implications of the findings
   - Provides context a hardware engineer would need to prioritize fixes
   - Notes any cross-finding patterns or dependencies

4. "conclusion": A 2-3 sentence conclusion that:
   - Gives a clear next-step recommendation
   - States whether the board is ready for production review or needs revision

Output ONLY a valid JSON object with those 4 string keys. No markdown fences, no extra text.""",
                expected_output="JSON object with executive_summary, risk_assessment, engineering_commentary, conclusion.",
                agent=agent,
            )

            crew = Crew(agents=[agent], tasks=[task], verbose=False)
            result = crew_kickoff_with_retry(crew, max_retries=3, base_wait=10.0)
            narratives = parse_raw_output(result.raw)

            # Validate expected keys
            expected_keys = {"executive_summary", "risk_assessment",
                             "engineering_commentary", "conclusion"}
            if not expected_keys.issubset(narratives.keys()):
                missing = expected_keys - set(narratives.keys())
                logger.warning(f"LLM narrative missing keys {missing} — using partial results")

            logger.info("LLM narrative sections generated successfully.")
            return narratives

        except Exception as e:
            logger.warning(f"LLM narrative generation failed (falling back to deterministic): {e}")
            return None

    # ── Pass 3: Final Report Rendering ────────────────────────────────────────

    def _render_final_report(self, data: Dict[str, Any],
                             narratives: Optional[Dict[str, str]]) -> str:
        """Merge deterministic data + LLM narratives into the final Markdown report."""
        lines: List[str] = []

        # ── Report Header ─────────────────────────────────────────────────────
        lines.extend([
            f"# 🔬 PCB Design Audit Report: {self._md(self.board_name)}",
            "",
            "---",
            "",
            "| Field | Value |",
            "| --- | --- |",
            f"| **Board** | `{self._md(self.board_name)}` |",
            f"| **Generated** | `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}` |",
            f"| **Run ID** | `{self._md(data['run_summary'].get('run_id', 'N/A'))}` |",
            f"| **Model** | `{self._md(self.model_name)}` |",
            f"| **QA Status** | `{self._md(data['qa_status'].upper())}` |",
            f"| **Risk Level** | `{self._risk_emoji(data['risk_level'])} {data['risk_level']}` |",
            "",
        ])

        # ── Board Overview ────────────────────────────────────────────────────
        bov = data["board_overview"]
        lines.extend([
            "## 📋 Board Overview",
            "",
        ])

        type_breakdown = bov.get("type_breakdown", {})
        if type_breakdown:
            lines.append("| Component Type | Count |")
            lines.append("| --- | --- |")
            for ctype, count in sorted(type_breakdown.items(), key=lambda x: -x[1]):
                lines.append(f"| {self._md(ctype.replace('_', ' ').title())} | {count} |")
            lines.append("")

        lines.extend([
            f"- Total named components: **{bov.get('named_components', 0)}**",
            f"- Total nets: **{bov.get('total_nets', 0)}**",
            f"- Total tracks: **{bov.get('total_tracks', 0)}**",
            f"- Total layers: **{bov.get('total_layers', 0)}**",
            "",
        ])

        # ── Executive Summary (LLM or fallback) ──────────────────────────────
        lines.extend(["## 📝 Executive Summary", ""])

        if narratives and narratives.get("executive_summary"):
            lines.append(narratives["executive_summary"])
        else:
            # Deterministic fallback
            lines.extend([
                f"Analysis of **{self._md(self.board_name)}** completed after "
                f"**{data['iterations_done']}/{data['max_iterations']}** iterations. "
                f"QA status: **{data['qa_status'].upper()}**. "
                f"**{len(data['accepted'])}** validated findings published, "
                f"**{len(data['rejected'])}** excluded by safety validators.",
            ])
        lines.append("")

        # ── Risk Assessment (LLM or fallback) ─────────────────────────────────
        lines.extend(["## ⚠️ Risk Assessment", ""])
        lines.append(f"**Overall Risk: {self._risk_emoji(data['risk_level'])} {data['risk_level']}**")
        lines.append("")

        if narratives and narratives.get("risk_assessment"):
            lines.append(narratives["risk_assessment"])
        else:
            high_count = len(data["findings_by_severity"].get("high", []))
            med_count = len(data["findings_by_severity"].get("medium", []))
            low_count = len(data["findings_by_severity"].get("low", []))
            lines.append(
                f"Findings breakdown: {high_count} high, {med_count} medium, {low_count} low severity. "
                f"{data['metrics']['hallucination_count']} hallucination(s) detected and excluded."
            )
        lines.append("")

        # ── Approval Blockers ─────────────────────────────────────────────────
        if data["blockers"]:
            lines.extend(["## 🚫 Approval Blockers", ""])
            for blocker in data["blockers"]:
                lines.append(f"- ❌ `{self._md(blocker)}`")
            lines.append("")

        # ── Findings by Severity ──────────────────────────────────────────────
        severity_order = [("high", "🔴"), ("medium", "🟡"), ("low", "🟢")]

        for sev, emoji in severity_order:
            findings = data["findings_by_severity"].get(sev, [])
            if not findings:
                continue

            lines.extend([
                f"## {emoji} {sev.upper()}-Severity Findings ({len(findings)})",
                "",
            ])

            for i, finding in enumerate(findings, 1):
                lines.extend(self._render_finding_card(finding, i))

        # No findings at all
        if not data["accepted"]:
            lines.extend([
                "## ✅ Findings",
                "",
                "No validator-approved findings. The board passed all automated checks.",
                "",
            ])

        # ── Engineering Commentary (LLM or skip) ─────────────────────────────
        if narratives and narratives.get("engineering_commentary"):
            lines.extend([
                "## 🔧 Engineering Commentary",
                "",
                narratives["engineering_commentary"],
                "",
            ])

        # ── Action Checklist ──────────────────────────────────────────────────
        lines.extend(["## ✅ Action Checklist", ""])
        if data["deduped_actions"]:
            # Sort by severity (high first)
            sev_order = {"high": 0, "medium": 1, "low": 2}
            sorted_actions = sorted(
                data["deduped_actions"],
                key=lambda a: sev_order.get(a.get("severity", "low"), 3)
            )
            for action in sorted_actions:
                components = ", ".join(action["components"])
                sev_emoji = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(
                    action.get("severity", "low"), "⚪"
                )
                lines.append(
                    f"- [ ] {sev_emoji} **[{self._md(components)}]** "
                    f"{self._md(action['recommendation'])}"
                )
        else:
            lines.append("No actions required.")
        lines.append("")

        # ── Excluded Findings Audit ───────────────────────────────────────────
        lines.extend(["## 🔍 Excluded Findings Audit", ""])
        if data["rejected"]:
            lines.append(
                "The following findings were excluded by safety validators to ensure report integrity."
            )
            lines.append("")
            lines.append("| Finding ID | Component / Net | Source Agent | Exclusion Reason |")
            lines.append("| --- | --- | --- | --- |")
            for finding in data["rejected"]:
                lines.append(
                    "| `{fid}` | {target} | {source} | {reasons} |".format(
                        fid=self._md(finding.get("finding_id", "")[:16]),
                        target=self._md(finding.get("component_or_net", "")),
                        source=self._md(finding.get("source_agent", "")),
                        reasons=self._md("; ".join(finding.get("rejection_reasons", []))),
                    )
                )
        else:
            lines.append("No findings were excluded.")
        lines.append("")

        # ── Analysis Quality Metrics ──────────────────────────────────────────
        metrics = data["metrics"]
        lines.extend([
            "## 📊 Analysis Quality Metrics",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Agents deployed | `{metrics['agents_deployed']}` |",
            f"| Iterations used | `{metrics['iterations_used']} / {metrics['max_iterations']}` |",
            f"| Converged early | `{metrics['convergence']}` |",
            f"| Total findings (pre-filter) | `{metrics['total_findings']}` |",
            f"| Accepted findings | `{metrics['accepted_findings']}` |",
            f"| Excluded findings | `{metrics['rejected_findings']}` |",
            f"| Hallucinations detected | `{metrics['hallucination_count']}` |",
            "",
        ])

        if metrics.get("agent_names"):
            lines.append("**Agents:** " + ", ".join(f"`{a}`" for a in metrics["agent_names"] if a))
            lines.append("")

        # ── QA Details ────────────────────────────────────────────────────────
        lines.extend([
            "## 🛡️ QA Validation Details",
            "",
            f"- Hallucinations caught: `{len(data['hallucinations'])}`",
            f"- Missing coverage checks: `{len(data['missing_checks'])}`",
            f"- Must-cover components remaining: `{len(data['must_cover'])}`",
            f"- Unresolved conflicts: `{len(data['conflicts'])}`",
            "",
        ])

        # ── Prescan Candidates ────────────────────────────────────────────────
        prescan = data["prescan"]
        single_pin = prescan.get("single_pin_nets", [])
        decoupling = prescan.get("decoupling_issues", [])
        unconnected = prescan.get("unconnected_pins", [])

        if single_pin or decoupling or unconnected:
            lines.extend([
                "## 📎 Unverified Prescan Candidates",
                "",
                "These deterministic prescan candidates were detected before the main analysis "
                "and require engineering review.",
                "",
            ])

            if single_pin:
                lines.extend([
                    f"### Single-Pin Nets ({len(single_pin)})",
                    "",
                ])
                # Show up to 10 details
                for item in single_pin[:10]:
                    comp = item.get("component", "?")
                    pad = item.get("pad", "?")
                    net = item.get("net", "?")
                    lines.append(f"- `{self._md(comp)}` pad {self._md(pad)} → net `{self._md(net)}`")
                if len(single_pin) > 10:
                    lines.append(f"- ... and {len(single_pin) - 10} more")
                lines.append("")

            if decoupling:
                lines.extend([
                    f"### Decoupling Candidates ({len(decoupling)})",
                    "",
                ])
                for item in decoupling[:10]:
                    lines.append(f"- {self._md(item.get('description', str(item)))}")
                if len(decoupling) > 10:
                    lines.append(f"- ... and {len(decoupling) - 10} more")
                lines.append("")

            if unconnected:
                lines.extend([
                    f"### Unconnected Pins ({len(unconnected)})",
                    "",
                ])
                for item in unconnected[:10]:
                    lines.append(f"- {self._md(item.get('description', str(item)))}")
                if len(unconnected) > 10:
                    lines.append(f"- ... and {len(unconnected) - 10} more")
                lines.append("")

        # ── Conclusion (LLM or fallback) ──────────────────────────────────────
        lines.extend(["## 📌 Conclusion", ""])
        if narratives and narratives.get("conclusion"):
            lines.append(narratives["conclusion"])
        else:
            if data["qa_status"].lower() in ("approved", "approved_no_findings"):
                lines.append(
                    f"The **{self._md(self.board_name)}** board has passed all validation checks "
                    f"and is recommended for production review."
                )
            else:
                lines.append(
                    f"The **{self._md(self.board_name)}** board requires revision. "
                    f"Please address the {len(data['accepted'])} finding(s) listed above "
                    f"before proceeding to production review."
                )
        lines.append("")

        # ── Footer ────────────────────────────────────────────────────────────
        lines.extend([
            "---",
            "",
            f"*Report generated by KiCAD Multi-Agent PCB Validation System | "
            f"Model: {self._md(self.model_name)} | "
            f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}*",
            "",
        ])

        return "\n".join(lines)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _render_finding_card(self, finding: dict, index: int) -> List[str]:
        """Render a single finding as a card-style Markdown block."""
        sev = finding.get("severity", "low").lower()
        emoji = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(sev, "⚪")
        comp = finding.get("component_or_net", "N/A")
        desc = finding.get("description", "No description")
        impact = finding.get("impact", "No impact assessment")
        source = finding.get("source_agent", "unknown")
        recs = finding.get("recommendations", [])

        lines = [
            f"### {emoji} Finding {index}: {self._md(comp)}",
            "",
            f"- **Component / Net:** `{self._md(comp)}`",
            f"- **Severity:** {emoji} {self._md(sev.upper())}",
            f"- **Source Agent:** `{self._md(source)}`",
            f"- **Description:** {self._md(desc)}",
            f"- **Impact:** {self._md(impact)}",
        ]

        if recs:
            lines.append(f"- **Recommendation:** {self._md(recs[0])}")
            for rec in recs[1:]:
                lines.append(f"  - {self._md(rec)}")

        lines.append("")
        return lines

    def _load_json(self, filename: str) -> dict:
        path = os.path.join(self.run_dir, filename)
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _md(value) -> str:
        """Sanitize a value for safe Markdown table rendering."""
        return str(value).replace("|", "\\|").replace("\n", " ").strip()

    @staticmethod
    def _risk_emoji(level: str) -> str:
        return {"HIGH": "🔴", "MEDIUM": "🟡", "LOW": "🟢", "CLEAN": "✅"}.get(level, "⚪")
