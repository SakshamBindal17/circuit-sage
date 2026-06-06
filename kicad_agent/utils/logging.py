"""
Advanced, colored logging configurations and console stdout noise filters.
"""
import sys
import logging
from colorama import init, Fore, Style

# Initialize colorama for cross-platform color console logging
init(autoreset=True)


class CrewAIStdoutFilter:
    """Wraps sys.stdout to filter out noisy CrewAI internal terminal print operations."""
    def __init__(self, original_stdout):
        self.original_stdout = original_stdout
        self._silent_keywords = {
            "console.print", "rendering task", "crewai kickoff", "backstory",
            "verbose", "stdout filter", "sys.stdout", "task_output", "raw output"
        }

    def write(self, text):
        if not text or text.isspace():
            self.original_stdout.write(text)
            return

        normalized = text.lower()
        # Suppress CrewAI emoji console printing noise
        if any(kw in normalized for kw in self._silent_keywords) or normalized.startswith("["):
            return
            
        self.original_stdout.write(text)

    def flush(self):
        self.original_stdout.flush()


def install_stdout_filter():
    """Installs sys.stdout filter to silence console printing noise from CrewAI."""
    # Check if CREWAI_VERBOSE=true in env to let it flow through
    import os
    if os.getenv("CREWAI_VERBOSE", "false").lower() == "true":
        return
        
    if not isinstance(sys.stdout, CrewAIStdoutFilter):
        sys.stdout = CrewAIStdoutFilter(sys.stdout)


class ColoredFormatter(logging.Formatter):
    """Bespoke colored console log output formatter with custom level colors."""
    LEVEL_COLORS = {
        logging.DEBUG:    Fore.CYAN,
        logging.INFO:     Fore.GREEN,
        logging.WARNING:  Fore.YELLOW,
        logging.ERROR:    Fore.RED,
        logging.CRITICAL: Fore.RED + Style.BRIGHT
    }

    def format(self, record):
        color = self.LEVEL_COLORS.get(record.levelno, "")
        message = super().format(record)
        return f"{color}{message}{Style.RESET_ALL}"


class PlainFormatter(logging.Formatter):
    """Standard uncolored output formatter for persistent log files."""
    def format(self, record):
        return super().format(record)


def setup_logging(run_dir=None, level=logging.INFO):
    """Central log initializer. Handles Console streams and file outputs."""
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    try:
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # Clean existing handlers
    root_logger.handlers = []

    # Console stream handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_formatter = ColoredFormatter("%(asctime)s [%(name)s] [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    console_handler.setFormatter(console_formatter)
    root_logger.addHandler(console_handler)

    # Optional File Handler
    if run_dir:
        add_file_handler(run_dir)

    # Suppress third-party libraries noise
    for quiet_logger in ("LiteLLM", "litellm", "urllib3", "httpcore", "httpx", "crewai", "opentelemetry", "openai", "openai._base_client"):
        logging.getLogger(quiet_logger).setLevel(logging.WARNING)


def add_file_handler(run_dir: str):
    """Persists uncolored plain logs into target run workspace."""
    import os
    root_logger = logging.getLogger()
    log_file = os.path.join(run_dir, "run_execution.log")
    
    file_handler = logging.FileHandler(log_file, encoding='utf-8')
    file_formatter = PlainFormatter("%(asctime)s [%(name)s] [%(levelname)s] %(message)s")
    file_handler.setFormatter(file_formatter)
    root_logger.addHandler(file_handler)


def phase_banner(phase_name: str, details: str = ""):
    """Prints a prominent visual block separating analysis pipeline phases."""
    banner_width = 80
    border = "=" * banner_width
    details_str = f" ({details})" if details else ""
    padded_title = f" {phase_name}{details_str} ".center(banner_width, "=")
    
    print(f"\n{Fore.MAGENTA}{Style.BRIGHT}{border}")
    print(f"{Fore.MAGENTA}{Style.BRIGHT}{padded_title}")
    print(f"{Fore.MAGENTA}{Style.BRIGHT}{border}\n", flush=True)


def iteration_banner(iteration: int, max_iterations: int):
    """Prints a clear, localized loop iteration separator."""
    banner_width = 80
    border = "-" * banner_width
    title = f" LOOP ITERATION {iteration} / {max_iterations} ".center(banner_width, "-")
    
    print(f"\n{Fore.YELLOW}{Style.BRIGHT}{border}")
    print(f"{Fore.YELLOW}{Style.BRIGHT}{title}")
    print(f"{Fore.YELLOW}{Style.BRIGHT}{border}\n", flush=True)
