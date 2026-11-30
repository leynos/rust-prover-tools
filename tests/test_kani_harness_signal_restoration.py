"""Hold handler restoration to partial installation and normal exit."""

from __future__ import annotations

import signal

import pytest

from rust_prover_tools.kani_harness_signal import (
    SignalInterrupt,
    install_interrupt_handlers,
)


def test_a_partial_installation_restores_both_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure during the second install still restores the pair.

    Python can deliver a handler exception between bytecode instructions, so
    the SIGTERM installation can fail after the SIGINT handler was replaced.
    Both saved dispositions must still be restored, as they are on normal
    exit.
    """

    def previous(signum: int, frame: object) -> None:
        """Stand in for the embedding application's handler."""

    calls: list[tuple[int, object]] = []

    def installing(signum: int, handler: object) -> None:
        """Record each installation, failing the SIGTERM one once."""
        calls.append((signum, handler))
        if signum == signal.SIGTERM and len(calls) == 2:
            msg = "a handler exception interrupted installation"
            raise KeyboardInterrupt(msg)

    monkeypatch.setattr("signal.getsignal", lambda sig: previous)
    monkeypatch.setattr("signal.signal", installing)

    with (
        pytest.raises(KeyboardInterrupt, match="interrupted installation"),
        install_interrupt_handlers(SignalInterrupt()),
    ):
        pass

    assert calls[-2:] == [
        (signal.SIGINT, previous),
        (signal.SIGTERM, previous),
    ]
