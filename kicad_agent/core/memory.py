"""
MemoryLayer — Thread-safe, cross-iteration memory tracking and issue lifecycles.
Allows subsequent iterations to build on historical context and prevent repetitive LLM claims.
"""
import logging
import threading
from typing import Dict, List, Optional
from kicad_agent.config import MEMORY_CONTEXT_CHAR_LIMIT

logger = logging.getLogger("MemoryLayer")


class MemoryLayer:
    def __init__(self):
        self.lock = threading.Lock()
        self.agent_history: Dict[str, List[dict]] = {}
        self.issue_lifecycle: Dict[str, dict] = {}

    @classmethod
    def from_dict(cls, data: dict) -> "MemoryLayer":
        """Loads and instantiates MemoryLayer from serialized dict data."""
        inst = cls()
        if not data:
            return inst
        inst.agent_history = data.get("agent_history", {})
        inst.issue_lifecycle = data.get("issue_lifecycle", {})
        return inst

    def to_dict(self) -> dict:
        """Serializes current memory state into a clean dictionary."""
        with self.lock:
            return {
                "agent_history": self.agent_history,
                "issue_lifecycle": self.issue_lifecycle
            }

    def record(self, agent_name: str, result: dict, iteration: int) -> None:
        """Records agent iteration result thread-safely and updates issue lifecycle."""
        with self.lock:
            # Append history
            self.agent_history.setdefault(agent_name, []).append({
                "iteration": iteration,
                "status": result.get("status", "no_issue"),
                "severity": result.get("severity", "none"),
                "issues": result.get("issues", []),
                "recommendations": result.get("recommendations", [])
            })

            # Update lifecycle
            issues = result.get("issues", [])
            per_ref_verdicts = result.get("per_ref_verdicts", [])
            self._update_lifecycle(agent_name, issues, per_ref_verdicts, iteration)

    def _update_lifecycle(self, agent_name: str, issues: List[dict], per_ref_verdicts: List[dict], iteration: int) -> None:
        """Helper to maintain issue timeline keyed by agent_name and target reference."""
        # Step 1: Record all targets seen in the current findings
        current_findings = set()
        for iss in issues:
            if not isinstance(iss, dict):
                continue
            targets = iss.get("targets", [])
            for target in targets:
                if not isinstance(target, dict):
                    continue
                ref = target.get("ref", "")
                if not ref:
                    continue
                current_findings.add(ref)

                key = f"{agent_name}::{ref}"
                entry = self.issue_lifecycle.get(key)
                if entry:
                    entry["last_seen"] = iteration
                    entry["status"] = "active"
                    if iteration not in entry["iterations"]:
                        entry["iterations"].append(iteration)
                    
                    # Auto-escalate to persistent unresolved after 3+ sightings
                    if len(entry["iterations"]) >= 3:
                        entry["persistent_unresolved"] = True
                else:
                    self.issue_lifecycle[key] = {
                        "agent_name": agent_name,
                        "ref": ref,
                        "first_seen": iteration,
                        "last_seen": iteration,
                        "iterations": [iteration],
                        "status": "active",
                        "persistent_unresolved": False,
                        "resolved_iteration": None
                    }

        # Step 2: Resolve previously active issues if the agent reviewed the ref cleanly
        refs_covered_cleanly = set()
        for v in per_ref_verdicts:
            if isinstance(v, dict) and v.get("verdict") in ("reviewed_clean", "finding"):
                refs_covered_cleanly.add(v.get("ref", ""))

        for key, entry in self.issue_lifecycle.items():
            if entry.get("agent_name") == agent_name and entry.get("status") == "active":
                ref = entry.get("ref")
                if ref in refs_covered_cleanly and ref not in current_findings:
                    entry["status"] = "resolved"
                    entry["resolved_iteration"] = iteration
                    entry["persistent_unresolved"] = False

    def get_history(self, agent_name: str) -> List[dict]:
        """Returns recorded iteration history for a specific agent."""
        with self.lock:
            return self.agent_history.get(agent_name, [])

    def get_persisting_issues(self, agent_name: str, scope_refs: Optional[set] = None) -> List[dict]:
        """Collects lifecycle entries seen across multiple iterations for a specific agent."""
        persisting = []
        with self.lock:
            for key, entry in self.issue_lifecycle.items():
                if entry.get("agent_name") == agent_name and entry.get("status") == "active":
                    ref = entry["ref"]
                    if scope_refs is not None and ref not in scope_refs:
                        continue
                    if len(entry.get("iterations", [])) >= 2:
                        persisting.append({
                            "ref": ref,
                            "first_seen": entry["first_seen"],
                            "last_seen": entry["last_seen"],
                            "persistent_unresolved": entry.get("persistent_unresolved", False)
                        })
        return persisting

    def build_agent_context(self, agent_name: str, scope_refs: Optional[set] = None) -> str:
        """Formats agent memory blocks injected into execution descriptions."""
        history = self.get_history(agent_name)
        if not history:
            return ""

        parts = [f"YOUR PRIOR ITERATION HISTORY (Newest First):"]
        
        # Newest iteration first, truncate oldest if necessary
        for hist in reversed(history):
            iter_num = hist.get("iteration", 0)
            status = hist.get("status", "no_issue")
            severity = hist.get("severity", "none")
            issues = hist.get("issues", [])
            recs = hist.get("recommendations", [])

            part = [f"--- Pass {iter_num} ({status.upper()} | Severity: {severity.upper()}) ---"]
            if issues:
                part.append("Issues:")
                for i, iss in enumerate(issues[:4], 1):
                    # Current schema: targets[].ref; old schema fallback: component_or_net
                    targets = iss.get("targets", [])
                    if targets and isinstance(targets, list):
                        ref = ", ".join(t.get("ref", "?") for t in targets if isinstance(t, dict) and t.get("ref"))
                    else:
                        ref = iss.get("component_or_net", "?")
                    ref = ref or "?"
                    desc = iss.get("issue", "")
                    part.append(f"  {i}. [{ref}] {desc}")
            if recs:
                part.append("Recommendations:")
                for i, rec in enumerate(recs[:4], 1):
                    # Current schema: targets[].ref; old schema fallback: target_component_or_net
                    targets = rec.get("targets", [])
                    if targets and isinstance(targets, list):
                        ref = ", ".join(t.get("ref", "?") for t in targets if isinstance(t, dict) and t.get("ref"))
                    else:
                        ref = rec.get("target_component_or_net", "?")
                    ref = ref or "?"
                    text = rec.get("recommendation", "")
                    part.append(f"  {i}. [{ref}] {text}")
            
            parts.append("\n".join(part))

        # Persistent issue warnings
        persisting = self.get_persisting_issues(agent_name, scope_refs)
        if persisting:
            warn = ["\nPERSISTING PCB CONCERNS (Active across multiple runs):"]
            for p in persisting:
                flag = " [MANDATORY REVIEW]" if p["persistent_unresolved"] else ""
                warn.append(
                    f"  • Component '{p['ref']}' flagged since Pass {p['first_seen']}"
                    f" (Unresolved in last {p['last_seen']}){flag}"
                )
            warn.append("\nCRITICAL DIRECTIVE: Verify if these persisting issues are real or false positives.")
            warn.append("If a claim was incorrect, explicitly retract it to clear the checklist.")
            parts.append("\n".join(warn))

        text = "\n\n".join(parts)
        if len(text) > MEMORY_CONTEXT_CHAR_LIMIT:
            # Smart line-aligned truncation
            lines = text.split("\n")
            truncated = []
            char_count = 0
            for line in lines:
                char_count += len(line) + 1
                if char_count > MEMORY_CONTEXT_CHAR_LIMIT:
                    break
                truncated.append(line)
            text = "\n".join(truncated) + "\n... [history truncated for token safety]"

        return text
