"""Wait for reporter consent before running the fixture workload.

Run ``python -m tests.scopes.waiting ADDRESS OUTCOME`` inside the fixture.
ADDRESS is the reporter's Unix socket path. After consent, ``success`` exits
immediately and ``timeout`` sleeps for 20 seconds to exercise the deadline.

The helper connects to the private Unix channel and exits with status 77 when
the reporter denies consent or the bounded handshake expires. It prints a release
marker only after receiving consent.
"""

import socket
import sys
import time

from .barrier import await_consent

if __name__ == "__main__":
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(6)
        peer.connect(sys.argv[1])
        if not await_consent(peer, time.monotonic() + 6):
            sys.exit(77)
    print("released", flush=True)
    if sys.argv[2] == "timeout":
        time.sleep(20)
