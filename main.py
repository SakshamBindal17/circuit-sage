"""
Entry point for the KiCAD Multi-Agent PCB Validation System.
Delegates to the CLI module for all argument parsing and orchestration.

Usage:
    uv run python main.py --pcb "path/to/board.kicad_pcb"
    uv run python main.py --help
"""
from kicad_agent.cli import main

if __name__ == "__main__":
    main()
