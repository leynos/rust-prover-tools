"""Minimal disposable helper whose only workload is a bounded sleep."""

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
