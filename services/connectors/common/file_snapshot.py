"""Shared rule for repository snapshots: a file is stored only if it decodes as UTF-8 text with no NUL byte."""

from __future__ import annotations


def decode_text(data: bytes) -> str | None:
    """The file as text, or None when it is binary."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text
