"""
Centralized configuration management for the KiCAD Multi-Agent PCB Validation System.
Loads all environment variables, toggle switches, and hardcoded engineering thresholds in one place.
"""
import os
from dotenv import load_dotenv

# Ensure environment variables are loaded
load_dotenv(override=True)

# ── LLM & Model Settings ──────────────────────────────────────────────────────
MODEL = os.getenv("MODEL", "openai/meta/llama-3.3-70b-instruct")

# Provider configuration: intelligently route to the correct API provider.
# Handles the common case where .env has a real NVIDIA key but only a placeholder OpenAI key.
_nvidia_key = os.getenv("NVIDIA_API_KEY", "")
_openai_key = os.getenv("OPENAI_API_KEY", "")

# Treat placeholder keys as absent (common in .env templates)
_placeholder_markers = ("your-", "-here", "sk-your", "put-your", "replace")
_nvidia_real = bool(_nvidia_key) and not any(m in _nvidia_key.lower() for m in _placeholder_markers)
_openai_real = bool(_openai_key) and not any(m in _openai_key.lower() for m in _placeholder_markers)

if _nvidia_real and not _openai_real:
    # Only NVIDIA has a real key — use it (covers openai/meta/... NIM models too)
    os.environ["OPENAI_API_KEY"] = _nvidia_key
    os.environ["OPENAI_API_BASE"] = os.getenv("NVIDIA_API_BASE", "https://integrate.api.nvidia.com/v1")
elif _nvidia_real and _openai_real:
    # Both keys are real — inspect MODEL to decide routing
    _model_lower = MODEL.lower()
    # Route to NVIDIA if model uses NIM endpoint naming (openai/meta/..., openai/nvidia/..., nvidia/..., nim/...)
    if any(p in _model_lower for p in ("nvidia", "nim/", "meta/llama", "meta/", "openai/meta")):
        os.environ["OPENAI_API_KEY"] = _nvidia_key
        os.environ["OPENAI_API_BASE"] = os.getenv("NVIDIA_API_BASE", "https://integrate.api.nvidia.com/v1")
    # else: keep existing real OPENAI_API_KEY for native OpenAI models (gpt-4o, etc.)
elif _openai_real:
    pass  # Standard OpenAI API key and base
else:
    print("WARNING: No valid NVIDIA_API_KEY or OPENAI_API_KEY found in environment variables.")

# ── Execution Controls ────────────────────────────────────────────────────────
MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS", "5"))
DEBUG_MODE = os.getenv("DEBUG_MODE", "false").lower() == "true"
CREWAI_VERBOSE = os.getenv("CREWAI_VERBOSE", "false").lower() == "true"
LOG_RAW_PROMPTS = os.getenv("LOG_RAW_PROMPTS", "false").lower() == "true"

# ── Architectural Switches (Sir's Concerns) ──────────────────────────────────
ENABLE_CONTEXT_SLICING = os.getenv("ENABLE_CONTEXT_SLICING", "true").lower() == "true"
ENABLE_GRAPH_TRAVERSAL_GUARDS = os.getenv("ENABLE_GRAPH_TRAVERSAL_GUARDS", "true").lower() == "true"

# ── Token Tracking Setting ────────────────────────────────────────────────────
SHOW_TOKEN_USAGE = os.getenv("SHOW_TOKEN_USAGE", "false").lower() == "true"

# ── Token Budget (0 = unlimited; set to e.g. 2000000 to cap total tokens per run) ──
TOKEN_BUDGET_LIMIT = int(os.getenv("TOKEN_BUDGET_LIMIT", "0"))

# ── Hard Engineering Thresholds ───────────────────────────────────────────────
CERT_TOKEN_WARN = 8000
CERT_TOKEN_HARD_ASSERT = 16000
CONTEXT_CHAR_LIMIT = 150000
MEMORY_CONTEXT_CHAR_LIMIT = 5000
REPORT_CHAR_LIMIT = 45000
MAX_CONCURRENT_AGENTS = 3
HALLUCINATION_STUCK_THRESHOLD = int(os.getenv("HALLUCINATION_STUCK_THRESHOLD", "2"))
