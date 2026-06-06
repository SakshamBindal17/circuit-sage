"""
Atomic file writing utilities for secure data persistence.
"""
import os
import json
import tempfile


def atomic_write_json(path: str, data: dict) -> None:
    """Writes data to a temporary file in the same directory, then replaces
    the target path atomically. Guaranteed to be atomic on Windows and Linux."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    
    with tempfile.NamedTemporaryFile(
        mode='w', dir=directory, delete=False, suffix='.tmp', encoding='utf-8'
    ) as f:
        json.dump(data, f, indent=2)
        temp_path = f.name
        
    try:
        os.replace(temp_path, path)
    except Exception:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
