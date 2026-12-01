"""Pytest configuration.

Adds the src/ directory to sys.path so tests can import igor without an
editable install.  This is a development-only convenience; production
installs go through pyproject.toml.
"""
import sys
from pathlib import Path

# Insert src/ at the front of sys.path if it's not already there.
src = str(Path(__file__).parent / "src")
if src not in sys.path:
    sys.path.insert(0, src)
