import os
import json
import argparse
import pytest
from unittest.mock import patch, MagicMock

from kicad_agent.cli import get_file_sha256, main
from kicad_agent.core.schemas import PCBAnalysisState

def test_get_file_sha256(tmp_path):
    temp_file = tmp_path / "test_board.kicad_pcb"
    temp_file.write_text("sample content", encoding="utf-8")
    
    # Expected SHA-256 of "sample content"
    expected_hash = "571ca3b4ef92a81f8c062f2c2437b9116435d1575589a7b64a5c607d058fde0d"
    assert get_file_sha256(str(temp_file)) == expected_hash

def test_resume_argument_parsing():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-r", "--resume",
        action="store_true",
    )
    args = parser.parse_args(["-r"])
    assert args.resume is True

@patch("kicad_agent.cli.get_file_sha256")
@patch("kicad_agent.cli.PCBAnalysisFlow")
@patch("kicad_agent.cli.ReportGeneratorAgent")
@patch("kicad_agent.cli.add_file_handler")
def test_main_resume_success(mock_add_file_handler, mock_report_agent, mock_flow, mock_sha256, tmp_path):
    # Setup files mimicking a run
    board_path = tmp_path / "test_board.kicad_pcb"
    board_path.write_text("board content", encoding="utf-8")
    
    mock_sha256.return_value = "mocked-hash"
    
    runs_dir = tmp_path / "runs" / "test_board"
    runs_dir.mkdir(parents=True)
    
    run_id = "testrun12345"
    run_dir = runs_dir / run_id
    run_dir.mkdir()
    
    # Write latest_run_id.txt
    (runs_dir / "latest_run_id.txt").write_text(run_id, encoding="utf-8")
    
    # Write parsed_board.json, agent_manifest.json, and iteration_state.json
    parsed_board_data = {"components": [], "nets": [], "parser_metadata": {}}
    (run_dir / "parsed_board.json").write_text(json.dumps(parsed_board_data), encoding="utf-8")
    
    agent_manifest_data = {"dynamic_agents_to_spawn": []}
    (run_dir / "agent_manifest.json").write_text(json.dumps(agent_manifest_data), encoding="utf-8")
    
    checkpoint_state = {
        "iteration": 1,
        "board_hash": "mocked-hash",
        "validator_feedback_history": [{"status": "needs_revision"}]
    }
    (run_dir / "iteration_state.json").write_text(json.dumps(checkpoint_state), encoding="utf-8")
    
    # Set up flow mock
    mock_flow_instance = MagicMock()
    mock_flow_instance.state = PCBAnalysisState()
    mock_flow_instance.kickoff.return_value = "needs_revision"
    mock_flow.return_value = mock_flow_instance
    
    # Set up report agent mock
    mock_reporter_instance = MagicMock()
    mock_report_agent.return_value = mock_reporter_instance
    
    # Run main with patched sys.argv
    test_args = [
        "main.py",
        "-p", str(board_path),
        "-r",
        "-i", "3"
    ]
    
    with patch("sys.argv", test_args), patch("kicad_agent.cli.os.path.dirname") as mock_dirname:
        # Mock dirname to return our tmp_path, so base_dir is tmp_path
        mock_dirname.side_effect = lambda x: str(tmp_path) if "kicad_agent" in str(x) else str(tmp_path)
        
        main()
        
    # Verify that Parse and Plan phases were skipped and flow was resumed
    assert mock_flow_instance.state.iteration == 1
    assert mock_flow_instance.state.board_hash == "mocked-hash"
    assert mock_flow_instance.kickoff.called

@patch("kicad_agent.cli.get_file_sha256")
@patch("kicad_agent.cli.PCBAnalysisFlow")
@patch("kicad_agent.cli.ReportGeneratorAgent")
@patch("kicad_agent.cli.add_file_handler")
@patch("builtins.input")
def test_main_interactive_resume_yes(mock_input, mock_add_file_handler, mock_report_agent, mock_flow, mock_sha256, tmp_path):
    board_path = tmp_path / "test_board.kicad_pcb"
    board_path.write_text("board content", encoding="utf-8")
    
    mock_sha256.return_value = "mocked-hash"
    mock_input.return_value = "y"
    
    runs_dir = tmp_path / "runs" / "test_board"
    runs_dir.mkdir(parents=True)
    
    run_id = "testrun12345"
    run_dir = runs_dir / run_id
    run_dir.mkdir()
    
    (runs_dir / "latest_run_id.txt").write_text(run_id, encoding="utf-8")
    
    parsed_board_data = {"components": [], "nets": [], "parser_metadata": {}}
    (run_dir / "parsed_board.json").write_text(json.dumps(parsed_board_data), encoding="utf-8")
    
    agent_manifest_data = {"dynamic_agents_to_spawn": []}
    (run_dir / "agent_manifest.json").write_text(json.dumps(agent_manifest_data), encoding="utf-8")
    
    checkpoint_state = {
        "iteration": 1,
        "board_hash": "mocked-hash",
        "validator_feedback_history": [{"status": "needs_revision"}]
    }
    (run_dir / "iteration_state.json").write_text(json.dumps(checkpoint_state), encoding="utf-8")
    
    mock_flow_instance = MagicMock()
    mock_flow_instance.state = PCBAnalysisState()
    mock_flow_instance.kickoff.return_value = "needs_revision"
    mock_flow.return_value = mock_flow_instance
    
    mock_reporter_instance = MagicMock()
    mock_report_agent.return_value = mock_reporter_instance
    
    test_args = [
        "main.py",
        "-p", str(board_path),
        "-i", "3"
    ]
    
    with patch("sys.argv", test_args), patch("kicad_agent.cli.os.path.dirname") as mock_dirname:
        mock_dirname.side_effect = lambda x: str(tmp_path) if "kicad_agent" in str(x) else str(tmp_path)
        main()
        
    assert mock_flow_instance.state.iteration == 1
    assert mock_flow_instance.state.board_hash == "mocked-hash"
    assert mock_flow_instance.kickoff.called

@patch("kicad_agent.cli.get_file_sha256")
@patch("kicad_agent.cli.PCBAnalysisFlow")
@patch("kicad_agent.cli.ReportGeneratorAgent")
@patch("kicad_agent.cli.add_file_handler")
@patch("kicad_agent.cli.ParserAgent")
@patch("kicad_agent.cli.PlannerAgent")
@patch("builtins.input")
def test_main_interactive_resume_no(mock_input, mock_planner, mock_parser, mock_add_file_handler, mock_report_agent, mock_flow, mock_sha256, tmp_path):
    board_path = tmp_path / "test_board.kicad_pcb"
    board_path.write_text("board content", encoding="utf-8")
    
    mock_sha256.return_value = "mocked-hash"
    mock_input.return_value = "n"
    
    runs_dir = tmp_path / "runs" / "test_board"
    runs_dir.mkdir(parents=True)
    
    run_id = "testrun12345"
    run_dir = runs_dir / run_id
    run_dir.mkdir()
    
    (runs_dir / "latest_run_id.txt").write_text(run_id, encoding="utf-8")
    
    parsed_board_data = {"components": [], "nets": [], "parser_metadata": {}}
    (run_dir / "parsed_board.json").write_text(json.dumps(parsed_board_data), encoding="utf-8")
    
    agent_manifest_data = {"dynamic_agents_to_spawn": []}
    (run_dir / "agent_manifest.json").write_text(json.dumps(agent_manifest_data), encoding="utf-8")
    
    checkpoint_state = {
        "iteration": 1,
        "board_hash": "mocked-hash",
        "validator_feedback_history": [{"status": "needs_revision"}]
    }
    (run_dir / "iteration_state.json").write_text(json.dumps(checkpoint_state), encoding="utf-8")
    
    mock_parser_instance = MagicMock()
    mock_parser_instance.parsed_data = parsed_board_data
    mock_parser.return_value = mock_parser_instance
    
    mock_planner_instance = MagicMock()
    mock_planner_instance.generate_manifest.return_value = json.dumps(agent_manifest_data)
    mock_planner.return_value = mock_planner_instance
    
    mock_flow_instance = MagicMock()
    mock_flow_instance.state = PCBAnalysisState()
    mock_flow_instance.kickoff.return_value = "needs_revision"
    mock_flow.return_value = mock_flow_instance
    
    mock_reporter_instance = MagicMock()
    mock_report_agent.return_value = mock_reporter_instance
    
    test_args = [
        "main.py",
        "-p", str(board_path),
        "-i", "3"
    ]
    
    with patch("sys.argv", test_args), patch("kicad_agent.cli.os.path.dirname") as mock_dirname:
        mock_dirname.side_effect = lambda x: str(tmp_path) if "kicad_agent" in str(x) else str(tmp_path)
        main()
        
    assert mock_flow_instance.state.iteration == 0
    assert mock_parser.called
    assert mock_planner.called
    assert mock_flow_instance.kickoff.called
