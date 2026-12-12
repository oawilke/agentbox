"""Run one explicitly approved host command, with bounded in-memory output."""
import os
import selectors
import signal
import subprocess
import time

from .request import CommandArguments, CommandResult


MAX_OUTPUT_BYTES = 64 * 1024


def kill_command(process: subprocess.Popen) -> None:
    # Commands may start children. Terminate the whole new process group.
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def read_command_output(process: subprocess.Popen, deadline: float) -> tuple[bytes, bool, bool]:
    """Drain the pipe even after reaching the output limit so the command can finish."""
    output = bytearray()
    truncated = False
    timed_out = False

    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)

        while True:
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                kill_command(process)

            # Allow one second to drain output after killing the process group.
            if now >= deadline + 1:
                break

            if not selector.select(timeout=0.1):
                continue

            chunk = os.read(process.stdout.fileno(), 8192)
            if not chunk:
                break

            remaining = MAX_OUTPUT_BYTES - len(output)
            output.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True

    return bytes(output), truncated, timed_out


def execute_host_command(arguments: CommandArguments, on_start, on_finish) -> CommandResult:
    process = subprocess.Popen(
        arguments.argv,
        cwd=arguments.cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    on_start(process)

    try:
        deadline = time.monotonic() + arguments.timeout_seconds
        output, truncated, timed_out = read_command_output(process, deadline)

        # A command can close stdout before it exits.
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_command(process)
            process.wait()

        return CommandResult(
            exit_code=process.returncode,
            output=output.decode('utf-8', errors='replace'),
            output_truncated=truncated,
            timed_out=timed_out,
        )
    finally:
        kill_command(process)
        process.wait()
        process.stdout.close()
        on_finish(process)
