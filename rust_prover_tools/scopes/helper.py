"""Wait inside the scope until launcher consent verifies identity and membership.

The launcher invokes this file with ``-I -S`` and arguments ``address``,
``nice`` and literal payload argv. It therefore imports only the standard
library. The helper applies priority before requesting consent over the
single-use socket. Priority or consent denial exits with status 77. Only
consent allows the payload to replace the helper.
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
