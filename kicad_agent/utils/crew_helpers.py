"""
CrewAI custom kickoff and retry helper utilities.
"""
import time
import random
import logging

logger = logging.getLogger("CrewHelpers")

_RATE_LIMIT_PHRASES = (
    "rate_limit_exceeded",
    "RateLimitError",
    "Rate limit reached",
    "tokens per minute",
    "tokens per day",
)


def crew_kickoff_with_retry(crew, max_retries: int = 7, base_wait: float = 15.0):
    """Exponential back-off on rate-limit errors. Raises on non-rate-limit failures."""
    wait     = base_wait
    last_exc = None

    for attempt in range(1, max_retries + 1):
        try:
            return crew.kickoff()
        except Exception as exc:
            if any(p in str(exc) for p in _RATE_LIMIT_PHRASES) and attempt < max_retries:
                logger.warning(f"[Retry {attempt}/{max_retries}] Rate limit hit — waiting {wait:.0f}s (with jitter)...")
                jittered_wait = wait * (0.5 + random.random())  # 50%-150% of base
                time.sleep(jittered_wait)
                wait     = min(wait * 2, 120.0)
                last_exc = exc
            else:
                raise

    raise last_exc
