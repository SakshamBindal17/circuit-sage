"""
CompletenessChecker — Verifies uncovered board components and identifies coverage gaps.
Deterministic filters handle standard passives/connectors. Narrow LLMs classify remaining active ICs.
"""
import json
import logging
from typing import List
from kicad_agent.core.schemas import CompletenessResult
from kicad_agent.utils.text import normalize_net_name

logger = logging.getLogger("CompletenessChecker")


class CompletenessChecker:
    _PASSIVE_PREFIXES = ("R", "C", "FB", "MH", "TP", "H", "FID", "RN", "F", "NT", "JP")
    _CRITICAL_TYPES   = frozenset({
        "microcontroller", "regulator", "rf_ic", "crystal",
        "sensor", "power_ic", "driver", "oscillator", "ic",
    })
    _PASSIVE_TYPES    = frozenset({
        "resistor", "capacitor", "ferrite", "testpoint",
        "connector", "fiducial", "resistor_jumper", "inductor",
        "diode_led",
    })

    def __init__(self, llm=None):
        assert "connector" not in self._CRITICAL_TYPES, "connector must receive dedicated power-net check"
        # llm is ignored, kept for backwards compatibility if passed

    def run(self, ctx) -> CompletenessResult:
        uncovered                = self._find_uncovered(ctx)
        auto_ok, needs_llm       = self._classify_deterministic(uncovered, ctx)
        return self._build_result(auto_ok, needs_llm, ctx)

    def _find_uncovered(self, ctx) -> List[str]:
        return [
            ref for ref in ctx.component_catalog
            if ref not in ctx.covered_refs and ref not in ctx.uncoverable_refs
        ]

    def _classify_deterministic(self, uncovered: List[str], ctx) -> tuple:
        auto_ok:   List[str] = []
        needs_llm: List[str] = []

        normalized_power = {normalize_net_name(p) for p in ctx.power_net_names}

        for ref in uncovered:
            catalog    = ctx.component_catalog.get(ref, {})
            comp_type  = catalog.get("component_type", "unknown")
            footprint  = catalog.get("footprint", "").lower()
            value      = catalog.get("value", "").lower()
            ref_upper  = ref.upper()

            # Deterministic check for test points, net ties, shield frames, and jumpers
            if (
                any(ref_upper.startswith(p) for p in ("TP", "NT", "JP"))
                or "testpoint" in footprint
                or "test-point" in footprint
                or "jumper" in footprint
                or "jumper" in value
                or "shield-frame" in footprint
                or "shield_frame" in footprint
                or "shield-can" in footprint
                or "shield_can" in footprint
                or "shield frame" in footprint
            ):
                auto_ok.append(ref)
                continue

            # 1. Type-based
            if comp_type == "mechanical":
                auto_ok.append(ref)
                continue

            if comp_type in self._CRITICAL_TYPES:
                needs_llm.append(ref)
                continue

            if comp_type in self._PASSIVE_TYPES and comp_type != "connector":
                auto_ok.append(ref)
                continue

            # 2. Connector power check (critical connectors touch power nets)
            if comp_type in ("connector", "connector_testpoint") or (
                comp_type == "unknown" and ref_upper.startswith("J")
            ):
                comp_nets     = ctx.component_nets.get(ref, [])
                touches_power = any(
                    net in ctx.power_net_names
                    or normalize_net_name(net) in normalized_power
                    for net in comp_nets
                )
                if touches_power:
                    needs_llm.append(ref)
                else:
                    auto_ok.append(ref)
                continue

            # 3. Unknown type fallback
            if comp_type == "unknown":
                if any(ref_upper.startswith(p) for p in self._PASSIVE_PREFIXES):
                    auto_ok.append(ref)
                else:
                    needs_llm.append(ref)
                continue

            needs_llm.append(ref)

        return auto_ok, needs_llm

    def _build_result(self, auto_ok: List[str], must_cover_refs: List[str], ctx) -> CompletenessResult:
        missing_checks: List[str] = []
        must_cover:     List[str] = []
        ok_to_skip_notes: List[str] = []

        # Passive ok to skip notes
        for ref in auto_ok:
            catalog  = ctx.component_catalog.get(ref, {})
            val      = catalog.get("value", "?")
            ctype    = catalog.get("component_type", "unknown")
            # Only include connector, testpoint, or unknown types to prevent prompt blowout
            if ctype in ("connector", "unknown", "connector_testpoint", "testpoint"):
                ok_to_skip_notes.append(f"{ref} ({val}) — {ctype}, passive/low-significance, ok to skip")

        # Deterministic must cover
        for ref in must_cover_refs:
            catalog  = ctx.component_catalog.get(ref, {})
            val      = catalog.get("value", "?")
            must_cover.append(ref)
            missing_checks.append(f"{ref} ({val}) — Active IC or powered connector remains completely untested.")

        # Low coverage agent warnings
        low_cov_notes: List[str] = []
        for agent_name in ctx.low_coverage_agents:
            agent_cov  = ctx.agent_coverage.get(agent_name, {})
            n_covered  = len(agent_cov.get("covered_refs", []))
            low_cov_notes.append(
                f"{agent_name} analyzed only {n_covered} component(s) with no issues found "
                f"— coverage may be insufficient (LOW_COVERAGE_CLEAN warning)."
            )

        return CompletenessResult(
            missing_checks           = missing_checks,
            must_cover               = must_cover,
            low_coverage_agent_notes = low_cov_notes,
            ok_to_skip_notes         = ok_to_skip_notes,
        )
