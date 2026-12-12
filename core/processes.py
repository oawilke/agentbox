"""Bounded startup handshakes and shutdown for host-side child processes."""
import os
import select
import subprocess
import time


def read_ready_line(process, *, timeout, maximum, description) -> bytes:
    """Read exactly one bounded line, leaving subsequent protocol messages alone."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    while not output.endswith(b'\n'):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
            raise ValueError(f'Timed out starting the {description}.')
        if len(output) >= maximum:
            raise ValueError(f'The {description} returned an invalid readiness line.')
        chunk = os.read(process.stdout.fileno(), 1)
        if not chunk:
            raise ValueError(f'The {description} did not start.')
        output.extend(chunk)
    return bytes(output)


def stop_process(process, timeout=5) -> None:
    """Terminate a child, then force it to exit if it ignores termination."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
