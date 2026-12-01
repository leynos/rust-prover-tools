"""Run one real-process witness case in this isolated interpreter.

The witness tests start this script with ``python -I`` so a stuck settlement
cannot block the pytest process or its shutdown.
"""

from __future__ import annotations

import inspect
import sys
import typing as typ
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import tests.supervision_witness_children_support  # ruff: ignore[unused-import, module-import-not-at-top-of-file]
import tests.supervision_witness_live_support  # ruff: ignore[unused-import, module-import-not-at-top-of-file]
from tests.supervision_witness_cases_support import (  # ruff: ignore[module-import-not-at-top-of-file]
    _CASES,
)
from tests.supervision_witness_support import (  # ruff: ignore[module-import-not-at-top-of-file]
    SCENARIO_WATCHDOG_SECONDS,
    run_bounded,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

if __name__ == "__main__":
    case = _CASES[sys.argv[1]](Path(sys.argv[2]))
    if inspect.isawaitable(case):
        run_bounded(
            typ.cast("cabc.Coroutine[typ.Any, typ.Any, object]", case),
            deadline=SCENARIO_WATCHDOG_SECONDS,
        )
