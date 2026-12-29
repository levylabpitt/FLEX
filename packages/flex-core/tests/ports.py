"""Free ports for tests that start a whole FLEX process."""

import socket


def free_block() -> int:
    """A station port whose events port (+1), runner port (+10) and its events port (+11)
    are all free: the four a host binds."""
    while True:
        held = []
        try:
            first = socket.socket()
            first.bind(("127.0.0.1", 0))
            held.append(first)
            port = first.getsockname()[1]
            for offset in (1, 10, 11):
                s = socket.socket()
                held.append(s)
                s.bind(("127.0.0.1", port + offset))
            return port
        except OSError:
            continue
        finally:
            for s in held:
                s.close()
