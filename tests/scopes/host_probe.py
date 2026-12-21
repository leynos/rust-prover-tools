"""Explicit disposable container tests. Never discover in the ordinary suite."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from .retention_support import exercise

FIXTURE_UID = 1000


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_retention(tmp_path: Path, outcome: str) -> None:
    """Observe terminal evidence, collision, collection and deliberate reuse."""
    if any((
        os.getenv("SCOPE_FIXTURE") != "1",
        not Path("/run/.containerenv").exists(),
        os.getuid() != FIXTURE_UID,
        sys.version_info[:2] != (3, 14),
    )):
        pytest.fail("requires the isolated Rocky scope fixture")
    asyncio.run(exercise(tmp_path, outcome))
