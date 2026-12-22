"""The manifest's Bluetooth matchers must cover the known device names."""

from __future__ import annotations

import json
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
from walkingpad_controller import FTMS_NAME_PREFIXES, SPERAX_NAME_PREFIXES

MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "king_smith"
    / "manifest.json"
)
PATTERNS = [
    matcher["local_name"] for matcher in json.loads(MANIFEST.read_text())["bluetooth"]
]


def is_discovered(name: str) -> bool:
    """Match like Home Assistant: case-sensitive, with wildcards."""
    return any(fnmatchcase(name, pattern) for pattern in PATTERNS)


@pytest.mark.parametrize("prefix", FTMS_NAME_PREFIXES + SPERAX_NAME_PREFIXES)
def test_library_name_prefixes_are_discovered(prefix):
    """A name the library knows must not need manual setup."""
    assert is_discovered(f"{prefix}123456")


def test_korean_c2_is_discovered():
    """WalkingPad C2 (WPS1F), issue #37."""
    assert is_discovered("KS-BDC2")
