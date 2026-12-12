"""Start a private tmux session when popup mode is launched from a normal terminal."""
import os
import json
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import uuid

from .host_bridge import prepare_approval_directory
from .paths import APP_DIRECTORY, find_executable


def require_tmux():
    """Check the optional dependency before creating project or Docker state."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError('Popup approvals need an interactive host terminal.')

    executable = find_executable('tmux')
    result = subprocess.run([executable, '-V'], capture_output=True, text=True, timeout=5, check=True)
    version = re.search(r'tmux (\d+)\.(\d+)', result.stdout)
    if not version or tuple(map(int, version.groups())) < (3, 3):
        raise ValueError('Popup approvals require tmux 3.3 or later.')
    return executable


def session_command(address, arguments):
    """Quote agent arguments for the shell so tmux cannot interpret them."""
    context = {
        'directory': str(Path.cwd()),
        'environment': {name: os.environ.get(name) for name in ('PYTHONPATH', 'TMUX_TMPDIR')},
    }
    command = [sys.executable, '-B', '-m', 'core.tmux', address, json.dumps(context), *arguments]
    return 'exec ' + shlex.join(command)


def read_exit_status(listener):
    """A detached session leaves without reporting an exit code."""
    listener.settimeout(0.2)
    try:
        connection, _ = listener.accept()
    except socket.timeout:
        return None

    with connection:
        connection.settimeout(1)
        with connection.makefile('rb') as reader:
            status = json.loads(reader.read(64 * 1024))

    if status.get('error'):
        print(status['error'], file=sys.stderr)
    return status['code']


def start_session(arguments):
    """Run in a dedicated server whose last pane closes with the agent."""
    executable = require_tmux()
    runtime = prepare_approval_directory()
    server = 'agentbox-' + uuid.uuid4().hex[:12]
    environment = dict(os.environ, TMUX_TMPDIR=str(runtime))
    server_arguments = [executable, '-L', server, '-f', '/dev/null']

    # Only the exit status crosses the socket. Arguments and approvals stay off disk.
    with tempfile.TemporaryDirectory(prefix='tmux-', dir=runtime) as temporary:
        address = str(Path(temporary) / 'exit.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(address)
            listener.listen(1)

            command = [
                *server_arguments, 'new-session', '-s', 'agentbox', '-n', 'agent',
                '-e', f'PYTHONPATH={APP_DIRECTORY}/',
                '/bin/sh', '-c', session_command(address, arguments),
            ]
            result = subprocess.run(command, env=environment, check=False)
            status = read_exit_status(listener)

    if status is not None:
        return status

    # A detached agent keeps running in its private server.
    alive = subprocess.run(
        [*server_arguments, 'has-session', '-t', 'agentbox'],
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    if alive.returncode != 0:
        return result.returncode or 1

    attach = shlex.join([*server_arguments, 'attach-session', '-t', 'agentbox'])
    print(f'Agentbox is still running. Reattach with: TMUX_TMPDIR={shlex.quote(str(runtime))} {attach}')
    return result.returncode


def report_exit(address, code, error=None):
    """Return the agent's exit status to the attached caller, if it is still there."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1)
            connection.connect(address)
            connection.sendall(json.dumps({'code': code, 'error': error}).encode())
    except OSError:
        pass  # The user may have detached; the session can still finish normally.


def run_session(address, launch_context, arguments):
    """Use the normal CLI error handling and preserve its exit code across tmux."""
    from .cli import run

    context = json.loads(launch_context)
    os.chdir(context['directory'])
    for name, value in context['environment'].items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    sys.argv = ['agentbox', *arguments]
    code = 1
    message = None
    try:
        run()
    except SystemExit as error:
        if isinstance(error.code, int):
            code = error.code
        elif error.code is None:
            code = 0
        else:
            message = str(error.code)
        raise
    finally:
        report_exit(address, code, message)


if __name__ == '__main__':
    run_session(sys.argv[1], sys.argv[2], sys.argv[3:])
