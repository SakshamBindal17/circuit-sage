"""
RunTracer — Thread-safe, asynchronous event logging and execution metrics collector.
Drains metrics inside a dedicated consumer thread to guarantee no file write lockouts.
"""
import os
import json
import queue
import logging
import threading
from typing import Optional
from kicad_agent.utils.file_io import atomic_write_json
from kicad_agent.config import TOKEN_BUDGET_LIMIT

logger = logging.getLogger("RunTracer")


class BudgetExhaustedError(Exception):
    """Raised when the cumulative token usage exceeds the configured TOKEN_BUDGET_LIMIT."""
    pass


class RunTracer:
    def __init__(self, run_dir: str):
        self.run_dir = run_dir
        self.trace_file = os.path.join(run_dir, "run_trace.jsonl")
        self.queue = queue.Queue()
        self.active = True
        
        # Accumulators
        self.total_prompt_tokens = "unknown"
        self.total_completion_tokens = "unknown"
        self.all_events = []
        
        # Spawn asynchronous logging consumer thread
        self.thread = threading.Thread(target=self._writer_loop, daemon=True)
        self.thread.start()

    def log(self, event: dict) -> None:
        """Appends metrics to the tracing queue thread-safely."""
        if not self.active or event is None:
            return
        self.queue.put(event)

    def _writer_loop(self) -> None:
        """Consumer thread worker. Drains event log items to the workspace."""
        try:
            with open(self.trace_file, 'a', encoding='utf-8') as f:
                while self.active or not self.queue.empty():
                    try:
                        event = self.queue.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    
                    if event is None:
                        # Shutdown sentinel received
                        self.queue.task_done()
                        break
                        
                    # Aggregate tokens
                    p_tok = event.get("prompt_tokens", "unknown")
                    c_tok = event.get("completion_tokens", "unknown")
                    
                    if isinstance(p_tok, int) and isinstance(c_tok, int):
                        if self.total_prompt_tokens == "unknown":
                            self.total_prompt_tokens = p_tok
                        else:
                            self.total_prompt_tokens += p_tok
                            
                        if self.total_completion_tokens == "unknown":
                            self.total_completion_tokens = c_tok
                        else:
                            self.total_completion_tokens += c_tok
                            
                    self.all_events.append(event)
                    
                    # Write plain JSONL entry
                    f.write(json.dumps(event) + "\n")
                    f.flush()
                    self.queue.task_done()
        except Exception as e:
            logger.error(f"RunTracer background thread crashed: {e}")

    def check_budget(self) -> None:
        """Raises BudgetExhaustedError if cumulative tokens exceed TOKEN_BUDGET_LIMIT."""
        if TOKEN_BUDGET_LIMIT <= 0:
            return  # Unlimited
        total = 0
        if isinstance(self.total_prompt_tokens, int):
            total += self.total_prompt_tokens
        if isinstance(self.total_completion_tokens, int):
            total += self.total_completion_tokens
        if total >= TOKEN_BUDGET_LIMIT:
            raise BudgetExhaustedError(
                f"Token budget exhausted: {total:,} tokens used >= {TOKEN_BUDGET_LIMIT:,} limit. "
                f"Set TOKEN_BUDGET_LIMIT=0 (unlimited) or increase the limit."
            )

    def close(self) -> None:
        """Sends shutdown sentinel and joins background thread cleanly."""
        if not self.active:
            return
        self.active = False
        self.queue.put(None)  # Sentinel
        self.thread.join(timeout=5.0)
        logger.debug("RunTracer closed cleanly.")

    def write_summary(self, extra_meta: Optional[dict] = None) -> None:
        """Saves overall execution totals and tokens to run_summary.json."""
        summary_path = os.path.join(self.run_dir, "run_summary.json")
        
        total_tokens = "unknown"
        if isinstance(self.total_prompt_tokens, int) and isinstance(self.total_completion_tokens, int):
            total_tokens = self.total_prompt_tokens + self.total_completion_tokens
            
        summary_data = {
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "total_tokens": total_tokens,
            "total_logged_events": len(self.all_events)
        }
        if extra_meta:
            summary_data.update(extra_meta)
            
        atomic_write_json(summary_path, summary_data)
        from kicad_agent import config
        if config.SHOW_TOKEN_USAGE:
            logger.info(
                f"Run summary written to {summary_path}. "
                f"Total Tokens: {total_tokens}"
            )
        else:
            logger.info(f"Run summary written to {summary_path}.")
