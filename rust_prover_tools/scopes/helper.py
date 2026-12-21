"""Run inside the new scope, without importing the reporter or any bus client."""

from __future__ import annotations

import json
import os
import socket
import sys


def main() -> None:
    """Apply process settings, wait for one consent byte and replace the helper."""
    address, nice, *argv = sys.argv[1:]
    if nice != "None":
        os.setpriority(os.PRIO_PROCESS, 0, int(nice))
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(10)
        channel.connect(address)
        with channel.makefile("rb") as stream:
            environment = json.loads(stream.readline())
            channel.sendall(b"?")
            if stream.read(1) != b"!":
                sys.exit(77)
    # Replace the already verified scope member without a second launcher.
    os.execvpe(argv[0], argv, environment)  # ruff: ignore[start-process-with-no-shell]


if __name__ == "__main__":
    main()
