"""Wait inside the scope until launcher consent verifies identity and membership.

Apply the selected priority and replace this process with the literal payload.
"""

from __future__ import annotations

import json
import os
import socket
import sys


def main() -> None:
    """Apply process settings, wait for one consent byte and replace the helper."""
    address, nice, *argv = sys.argv[1:]
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(10)
        channel.connect(address)
        with channel.makefile("rb") as stream:
            environment = json.loads(stream.readline())
            try:
                if nice != "None":
                    os.setpriority(os.PRIO_PROCESS, 0, int(nice))
            except PermissionError:
                channel.sendall(b"N")
                stream.read(1)  # Keep the denial observable until the reporter closes.
                sys.exit(77)
            channel.sendall(b"?")
            if stream.read(1) != b"!":
                sys.exit(77)
    # Replace the already verified scope member without a second launcher.
    os.execvpe(argv[0], argv, environment)  # ruff: ignore[start-process-with-no-shell]


if __name__ == "__main__":
    main()
