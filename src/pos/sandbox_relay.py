"""Runs inside the sandbox, in front of a shell command: the network relay.

Usage: python -I sandbox_relay.py <proxy socket> <port> <command...>

The sandbox has only its own loopback. This listens on 127.0.0.1:<port>
there and passes each connection on to pos's proxy through a Unix socket
bound into the sandbox; the command's HTTP(S)_PROXY variables point here.
Then it runs the command with the same input and output and exits with
its exit code, so the relay lives exactly as long as the command.

Standard library only, and no imports from pos: it runs on pos's Python
with -I (isolated), outside any venv.
"""

import signal
import socket
import subprocess
import sys
import threading


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while data := src.recv(65536):
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _relay(client: socket.socket, path: str) -> None:
    try:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        upstream.connect(path)
    except OSError:
        client.close()
        return
    back = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
    back.start()
    _pipe(client, upstream)
    back.join()
    client.close()
    upstream.close()


def _serve(server: socket.socket, path: str) -> None:
    while True:
        try:
            client, _ = server.accept()
        except OSError:
            return
        threading.Thread(target=_relay, args=(client, path), daemon=True).start()


def main(argv: list[str]) -> int:
    path, port, command = argv[0], int(argv[1]), argv[2:]
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))  # listening before the command starts: no race
    server.listen(64)
    server.set_inheritable(False)
    threading.Thread(target=_serve, args=(server, path), daemon=True).start()
    try:
        child = subprocess.Popen(command)
    except OSError as e:
        print(f"sandbox relay: cannot run {command[0]}: {e}", file=sys.stderr)
        return 127
    # Pass a polite stop on to the command rather than dying in front of it.
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda s, _f: child.send_signal(s))
    code = child.wait()
    return 128 - code if code < 0 else code  # killed by a signal: as sh reports it


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
