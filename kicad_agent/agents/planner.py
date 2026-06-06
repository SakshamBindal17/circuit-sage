"""
PlannerAgent — LLM-driven specialist agent allocator and re-planning engine.
Analyzes board density and creates the target specialist agent execution manifest.
"""
import json
import logging
from crewai import Agent, Task, Crew, LLM
from kicad_agent.utils.file_io import atomic_write_json
from kicad_agent.utils.text import parse_raw_output
from kicad_agent.core.schemas import DynamicAgentManifest, ReplanResult

logger = logging.getLogger("PlannerAgent")


class PlannerAgent:
    def __init__(self, parsed_data: dict, model_name: str, debug_mode: bool = True):
        self.parsed_data = parsed_data
        self.debug_mode  = debug_mode
        self.llm         = LLM(model=model_name, temperature=0.0)

    def _prune_data(self) -> str:
        """Packs and prunes massive PCB data maps to fit in a narrow Planner context window."""
        pruned = {
            "components": [
                {
                    "ref": c.get("reference", ""),
                    "value": c.get("value", ""),
                    "type": c.get("component_type", "unknown")
                }
                for c in self.parsed_data.get("components", [])
            ],
            # Planner only needs to know net structure, not pad details, to spawn agents.
            # Truncating nets list at 300 entries guarantees prompt is under 8000 chars.
            "nets": [n.get("name", "") for n in self.parsed_data.get("nets", [])[:300]]
        }
        return json.dumps(pruned, indent=2)

    def generate_manifest(self) -> str:
        """Generates dynamic specialist agents manifest using a structured Pydantic CrewAI agent."""
        pruned_board_str = self._prune_data()
        
        agent = Agent(
            role="Senior Principal Systems and Hardware Architect",
            goal=(
                "Analyze the provided PCB data and design a plan to spawn dynamic specialist "
                "agents specifically suited to inspect this board for engineering issues."
            ),
            backstory=(
                "You are a legendary systems hardware architect. You analyze custom circuit boards "
                "and decide which domain experts are needed to audit them. "
                "Your designs allocate resources conservatively to prevent cost/token bloat. "
                "If a board has only resistors and capacitors, do NOT spawn RF or high-speed agents."
            ),
            llm=self.llm,
            verbose=self.debug_mode,
        )

        task = Task(
            description=f"""Analyze the provided PCB board data and create a dynamic manifest.
            
BOARD DATA:
{pruned_board_str}

ALLOCATION GUIDELINES:
1. SPINDLE CHECK: Allocate only specialist agents whose expertise matches the actual components present.
   - Power Agent: Always required if there are power regulators, ICs, power rails (3V3, VDD, VCC).
   - RF Specialist: Only spawn if RF nets (e.g. /ANTENNA, /TX_AMP) or RF ICs are present.
   - High-Speed Digital: Only if high-speed MCU pins, crystal oscillators, or DDR chips are present.
   - Sensor/Interface Agent: Only if I2C/SPI sensors or connectors are present.
   - Connectivity Agent: Always recommended to verify routing topology and pin contentions.
2. Backstory/mandate must list exact chunks the agent is allowed to access using the typed ContextRequest array (e.g., [{{"kind": "domain", "ref": "power_nets"}}, {{"kind": "component", "ref": "U1"}}]).
3. Your final output must strictly follow the DynamicAgentManifest schema.

Create the manifest now.""",
            expected_output="JSON structure matching the DynamicAgentManifest Pydantic model.",
            agent=agent,
            output_pydantic=DynamicAgentManifest,
        )

        crew = Crew(agents=[agent], tasks=[task], verbose=self.debug_mode)
        
        # Retry up to 3 times on schema failure
        for attempt in range(1, 4):
            try:
                logger.info(f"Generating agent manifest (attempt {attempt}/3)...")
                result = crew.kickoff()
                # Expose the raw JSON string
                return result.raw
            except Exception as e:
                logger.warning(f"Manifest generation attempt {attempt} failed: {e}")
                if attempt == 3:
                    raise

    def replan_manifest(
        self, current_manifest: dict, strategic_report: dict, must_cover: list, uncoverable: list
    ) -> dict:
        """Conservative re-planning targeting gap coverage after a loop iteration fails QA."""
        if not must_cover:
            return {"rationale": "No must_cover gaps, no re-plan needed", "new_agents": []}

        # Format input details for replan prompt
        compact_board = self._prune_data()
        existing_agents = [a.get("agent_name") for a in current_manifest.get("dynamic_agents_to_spawn", [])]
        
        agent = Agent(
            role="PCB Audit Director",
            goal=(
                "Re-evaluate the agent allocation manifest based on uncovered components "
                "reported by the QA Validator. Spawn new narrow specialist agents only if a true "
                "coverage gap exists that cannot be handled by existing agents."
            ),
            backstory=(
                "You are the Director. You receive auditor reports and decide if new specialist "
                "roles need to be added to the team to audit missing details."
            ),
            llm=self.llm,
            verbose=self.debug_mode,
        )

        task = Task(
            description=f"""Re-plan the audit manifest to cover missing component gaps.
            
BOARD DATA:
{compact_board}

EXISTING AGENTS IN WORKSPACE:
{json.dumps(existing_agents, indent=2)}

UNCOVERED COMPONENTS FLAGGED BY QA (must_cover):
{json.dumps(must_cover, indent=2)}

UNCOVERABLE LOG:
{json.dumps(uncoverable, indent=2)}

STRATEGIC REPORT FINDINGS:
{json.dumps(strategic_report.get("aggregated_summary", {}), indent=2)}

YOUR MANDATE:
1. Examine if any of the uncovered components (must_cover) requires a dedicated specialist agent
   not already present in the existing team.
2. If yes, define the new specialist agent. Follow the DynamicAgentDef structure.
   - Do NOT duplicate any names in the EXISTING AGENTS list.
   - Keep the goal narrow and focused.
3. If no new agents are needed, output an empty new_agents list.
4. Output must match ReplanResult schema.

Execute the re-plan now.""",
            expected_output="JSON structure matching the ReplanResult Pydantic model.",
            agent=agent,
            output_pydantic=ReplanResult,
        )

        crew = Crew(agents=[agent], tasks=[task], verbose=self.debug_mode)
        try:
            logger.info("Executing Planner re-plan post pass-1...")
            result = crew.kickoff()
            parsed = parse_raw_output(result.raw)
            
            # Deduplicate new agents to avoid name clashes
            filtered_new = []
            seen_names = set(existing_agents)
            for a in parsed.get("new_agents", []):
                name = a.get("agent_name")
                if name and name not in seen_names:
                    filtered_new.append(a)
                    seen_names.add(name)
            
            parsed["new_agents"] = filtered_new
            return parsed
        except Exception as e:
            logger.error(f"Planner replan failed: {e}")
            return {"rationale": f"Re-plan failed: {e}", "new_agents": []}
