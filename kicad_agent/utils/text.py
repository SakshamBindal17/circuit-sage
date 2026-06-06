"""
Shared text processing and parsing utilities.
Consolidates brace extraction, markdown fence stripping, net name normalization, and edit-distance calculations.
"""
import re
import ast
import json
from typing import Optional


def normalize_net_name(net_name: str) -> str:
    """Strip leading /, lowercase, collapse _, -, spaces."""
    return re.sub(r'[/_\-\s]', '', net_name.lstrip('/').lower())


def edit_distance(a: str, b: str) -> int:
    """Standard Levenshtein distance calculation."""
    if len(a) < len(b):
        return edit_distance(b, a)
    if len(b) == 0:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            curr.append(min(
                prev[j]     + (ca != cb),   # substitution
                prev[j + 1] + 1,            # deletion
                curr[j]     + 1,            # insertion
            ))
        prev = curr
    return prev[-1]


def find_closest_match(query: str, candidates, max_distance: int = 2) -> Optional[str]:
    """Find the closest edit-distance candidate. Returns None if exceeds max_distance."""
    best, best_dist = None, max_distance + 1
    for c in candidates:
        d = edit_distance(query.upper(), c.upper())
        if d < best_dist:
            best, best_dist = c, d
    return best


def extract_first_json_object(raw: str) -> str:
    """Return the outermost {...} block using brace depth — handles nested braces and literal braces inside quotes correctly."""
    depth = 0
    start = raw.find("{")
    if start == -1:
        return raw

    in_string = False
    string_quote = None
    escaped = False

    for i, ch in enumerate(raw[start:], start):
        if escaped:
            escaped = False
            continue

        if ch == "\\":
            escaped = True
            continue

        if ch in ('"', "'"):
            if not in_string:
                in_string = True
                string_quote = ch
            elif ch == string_quote:
                in_string = False
                string_quote = None
            continue

        if not in_string:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return raw[start : i + 1]

    return raw[start:]  # malformed — return from first { to end


def parse_raw_output(raw: str) -> dict:
    """Parse LLM raw text → dict. Handles JSON, Python dict syntax, and markdown fences."""
    raw = raw.strip()
    # Strip markdown fences
    if raw.startswith("```"):
        lines = raw.split("\n")
        raw = "\n".join(lines[1:])
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3].rstrip()
            
    raw = extract_first_json_object(raw.strip())
    
    # Try Standard JSON
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
        
    # Fallback to Python dict syntax (ast.literal_eval)
    try:
        return ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        pass
        
    raise ValueError(f"Cannot parse LLM output as JSON or Python dict: {raw[:300]!r}")
