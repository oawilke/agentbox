"""Run one explicitly approved host command, with bounded in-memory output."""
import os
import selectors
import signal
import subprocess
import time


MAX_OUTPUT_BYTES = 64 * 1024


def kill_command(process: subprocess.Popen) -> None:
    # Commands may start children. Terminate the whole new process group.
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def execute_host_command(arguments, on_start, on_finish):
    process = subprocess.Popen(
        arguments['argv'], cwd=arguments['cwd'], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
    )
    on_start(process)
    deadline = time.monotonic() + arguments['timeout_seconds']
    output = bytearray()
    truncated = False
    timed_out = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    timed_out = True
                    kill_command(process)
                    if time.monotonic() >= deadline + 1:
                        break
                for key, _ in selector.select(timeout=0.1):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = MAX_OUTPUT_BYTES - len(output)
                    output.extend(chunk[:remaining])
                    truncated = truncated or len(chunk) > remaining
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_command(process)
            process.wait()
        return {
            'exit_code': process.returncode,
            'output': output.decode('utf-8', errors='replace'),
            'output_truncated': truncated,
            'timed_out': timed_out,
        }
    finally:
        kill_command(process)
        process.wait()
        process.stdout.close()
        on_finish(process)
