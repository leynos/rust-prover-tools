"""Turn a delivered SIGINT or SIGTERM into an awaitable stop for one run.

Signal handling lives here and nowhere else. The library installs no handlers,
so an embedding application keeps control; `install_interrupt_handlers`
installs SIGINT and SIGTERM for the duration of the supervised execution
phase, and `SignalInterrupt` records the first signal so the run can finalize
its report and return ``128 + signal``. Handler installation takes no
suspension point, and `SignalInterrupt.wait` installs nothing, so neither can
block the other. Discovery and route qualification run before those handlers
exist, so a signal there ends the process under its normal disposition instead
of being recorded for a phase that has not started.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import threading
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

__all__ = ("SignalInterrupt", "install_interrupt_handlers")

#: Native dispositions `signal.signal` can restore. The tuple is compared
#: without hashing, so an unhashable non-callable still reaches the typed
#: refusal below.
_SENTINEL_DISPOSITIONS = (signal.SIG_DFL, signal.SIG_IGN)


class SignalInterrupt:
    """A SIGINT/SIGTERM source the supervision layer can await.

    The library never installs a handler. This adapter owns the installation,
    restoration, and translation of a signal into an awaitable stop, so an
    embedding application's own signal policy is untouched.
    """

    def __init__(self) -> None:
        """Create a source that has received no signal."""
        self._signum: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None

    @property
    def signum(self) -> int | None:
        """The interrupting signal, or `None` while the run may continue."""
        return self._signum

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the source to the run's event loop."""
        self._loop = loop
        self._event = asyncio.Event()
        if self._signum is not None:
            self._event.set()

    @contextlib.contextmanager
    def installed(self) -> cabc.Generator[None]:
        """Install the handlers until the block exits.

        Installation itself belongs to `install_interrupt_handlers`; this
        method only names the conventional block form for a caller that
        already holds the source.

        Yields
        ------
        None
            The block during which the handlers are installed.
        """
        with install_interrupt_handlers(self):
            yield

    def _handle(self, signum: int, frame: object) -> None:
        """Record the first signal and release the monitor."""
        del frame
        if self._signum is None:
            self._signum = signum
        self._notify()

    def _notify(self) -> None:
        """Release the monitor when its loop is still usable."""
        loop = self._loop
        event = self._event
        if loop is None or event is None:
            return
        if not loop.is_closed():
            loop.call_soon_threadsafe(event.set)

    async def wait(self) -> None:
        """Wait until a signal asks the run to stop."""
        if self._signum is not None:
            return
        if self._event is None:
            self._event = asyncio.Event()
        await self._event.wait()


@contextlib.contextmanager
def install_interrupt_handlers(
    interrupt: SignalInterrupt,
) -> cabc.Generator[None]:
    """Install SIGINT and SIGTERM handlers for the duration of the block.

    Installation is synchronous and has no suspension point, so a caller
    cannot be pre-empted between recording the previous dispositions and
    replacing them. The installation loop is still inside the restoration
    block, because a handler exception delivered between the two
    ``signal.signal`` calls would otherwise leave the first replacement
    installed. Restoring every saved disposition is the block's exit action,
    whether installation completed, failed part-way, or the block exited
    normally.

    Parameters
    ----------
    interrupt : SignalInterrupt
        Source that receives each delivered signal.

    Yields
    ------
    None
        The block during which the handlers are installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    signums = (signal.SIGINT, signal.SIGTERM)
    previous = _validated_dispositions(signums)
    try:
        for signum in signums:
            signal.signal(signum, interrupt._handle)
        yield
    finally:
        for signum, disposition in previous.items():
            signal.signal(signum, typ.cast("typ.Any", disposition))


def _validated_dispositions(signums: tuple[int, ...]) -> dict[int, object]:
    """Return both previous dispositions, refusing any that cannot be restored.

    `signal.getsignal` reports the native disposition as `None` when a handler
    was installed outside Python, and `signal.signal` refuses to restore that
    value. Reading and validating every signal first keeps such a refusal from
    replacing one application handler and leaving the other untouched.
    """
    previous: dict[int, object] = {
        signum: signal.getsignal(signum) for signum in signums
    }
    for signum, disposition in previous.items():
        # A callable handler may be unhashable, so it is accepted before any
        # sentinel-set membership test can raise `TypeError`.
        if callable(disposition):
            continue
        if disposition in _SENTINEL_DISPOSITIONS:
            continue
        msg = (
            f"cannot restore the handler for signal {signum}: "
            "signal handler must be signal.SIG_IGN, signal.SIG_DFL, "
            "or a callable object"
        )
        raise TypeError(msg)
    return previous
