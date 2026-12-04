"""Prompt text and the version stored with each answer."""

from pathlib import Path

PROMPT_VERSION = "v1"
_DIR = Path(__file__).resolve().parent


def load_prompt(name: str) -> str:
    return (_DIR / name).read_text(encoding="utf-8")
