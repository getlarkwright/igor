"""Read-only gate for Igor.

check(command) raises RefusedError if the command is not permitted.
It must be called before any connection is opened.

Rules (from safety.md, US-1):
  Allowed:
    - CLI commands that start with "show" (case-insensitive).
    - Followed only by pipes from {match, include, no-more}.

  Always refused:
    1. Write/change keywords at the start of the command (or as a full command).
    2. Shell-escape tokens anywhere in the command.
    3. Chaining operators anywhere in the command.
    4. Any pipe operator not in the allowed set when the command starts with show.
    5. Commands that do not start with show at all.
"""
from __future__ import annotations

import re

from igor.errors import RefusedError

# ---------------------------------------------------------------------------
# Rule tables
# ---------------------------------------------------------------------------

# Ordered so longer / more-specific patterns come first.
# Each entry is (token_for_message, regex_to_match_anywhere_in_command).
_CHAINING_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("&&", re.compile(r"&&")),
    ("||", re.compile(r"\|\|")),
    (";", re.compile(r";")),
    ("\n", re.compile(r"\n")),
]

_SHELL_ESCAPE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("$(", re.compile(r"\$\(")),
    ("`", re.compile(r"`")),
    ("sudo", re.compile(r"\bsudo\b", re.IGNORECASE)),
    ("bash", re.compile(r"\bbash\b", re.IGNORECASE)),
    ("sh", re.compile(r"\bsh\b", re.IGNORECASE)),
    ("!", re.compile(r"!")),
]

# Keywords that are refused when they appear as the leading word of the command.
# "no " is special — it matches any command starting with "no " (note trailing space).
_LEADING_KEYWORD_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("configure", re.compile(r"^\s*configure\b", re.IGNORECASE)),
    ("conf t", re.compile(r"^\s*conf\s+t\b", re.IGNORECASE)),
    ("set", re.compile(r"^\s*set\b", re.IGNORECASE)),
    ("delete", re.compile(r"^\s*delete\b", re.IGNORECASE)),
    ("commit", re.compile(r"^\s*commit\b", re.IGNORECASE)),
    ("save", re.compile(r"^\s*save\b", re.IGNORECASE)),
    ("write", re.compile(r"^\s*write\b", re.IGNORECASE)),
    ("copy", re.compile(r"^\s*copy\b", re.IGNORECASE)),
    ("erase", re.compile(r"^\s*erase\b", re.IGNORECASE)),
    ("reload", re.compile(r"^\s*reload\b", re.IGNORECASE)),
    ("reboot", re.compile(r"^\s*reboot\b", re.IGNORECASE)),
    ("clear", re.compile(r"^\s*clear\b", re.IGNORECASE)),
    ("debug", re.compile(r"^\s*debug\b", re.IGNORECASE)),
    ("shutdown", re.compile(r"^\s*shutdown\b", re.IGNORECASE)),
    ("no ", re.compile(r"^\s*no\s+", re.IGNORECASE)),
]

# Pipe verbs that are allowed after "show".
_ALLOWED_PIPE_VERBS = {"match", "include", "no-more"}

# A single pipe segment after the "|" has been split away.
# Matches: optional whitespace, then the verb, then optional args.
_PIPE_SEGMENT_RE = re.compile(
    r"^\s*(?P<verb>[a-zA-Z][a-zA-Z0-9-]*)(?:\s+\S.*)?$"
)


def _refuse(token: str) -> None:
    raise RefusedError(
        f'Refused: "{token}" changes the device. Igor is read-only.'
    )


def check(command: str) -> None:
    """Check whether *command* is permitted.

    Raises RefusedError if any rule is violated.
    Returns None silently if the command is allowed.
    """
    # --- Rule: chaining operators (apply before anything else) ---
    for token, pattern in _CHAINING_RULES:
        if pattern.search(command):
            _refuse(token)

    # --- Rule: shell-escape tokens ---
    for token, pattern in _SHELL_ESCAPE_RULES:
        if pattern.search(command):
            _refuse(token)

    # --- Rule: write/change leading keywords ---
    for token, pattern in _LEADING_KEYWORD_RULES:
        if pattern.match(command):
            _refuse(token)

    # --- Rule: command must start with "show" ---
    if not re.match(r"^\s*show\b", command, re.IGNORECASE):
        _refuse(command.strip().split()[0] if command.strip() else command)

    # --- Rule: validate pipe operators (only match, include, no-more allowed) ---
    # Split on single "|" (we already refused "||" above).
    # The first segment is the show command itself; subsequent ones are pipes.
    parts = re.split(r"(?<!\|)\|(?!\|)", command)
    for pipe_part in parts[1:]:
        m = _PIPE_SEGMENT_RE.match(pipe_part)
        if m is None or m.group("verb").lower() not in _ALLOWED_PIPE_VERBS:
            verb = m.group("verb") if m else (pipe_part.strip().split()[0] if pipe_part.strip() else pipe_part)
            _refuse(f"| {verb}")
