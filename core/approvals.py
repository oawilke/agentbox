"""Host approval modes, shared request formatting and terminal review."""
from contextlib import contextmanager
from enum import Enum
import json
import subprocess
import sys
import textwrap
import threading
import time

from .host_bridge import ask_host_server
from .request import CommandArguments, GrantScope, HostRequest


class ApprovalMode(str, Enum):
    TERMINAL = 'terminal'
    POPUP = 'popup'
    SYSTEM = 'system'


def present_requests(requests, show, cancelled):
    """Present each request once, even when the user defers a decision."""
    already_shown = set()
    while not cancelled.is_set():
        request_id = requests.wait_for_pending(already_shown, cancelled)
        if request_id is None:
            return

        already_shown.add(request_id)
        try:
            show(requests, request_id)
        except (OSError, subprocess.SubprocessError):
            return  # A failed UI must never approve anything.


@contextmanager
def watch_requests(requests, show, cancelled, close):
    """Stop the approval UI with its launcher."""
    worker = threading.Thread(target=present_requests, args=(requests, show, cancelled), daemon=True)
    worker.start()
    try:
        yield
    finally:
        cancelled.set()
        requests.wake_waiters()
        close()
        worker.join(timeout=6)


def request_lines(request: HostRequest):
    # JSON quoting makes control characters and embedded newlines visible,
    # rather than letting an untrusted request redraw or spoof the terminal.
    arguments = request.arguments
    lines = [f'Request {request.request_id}', 'Reason: ' + json.dumps(arguments.reason)]

    if isinstance(arguments, CommandArguments):
        lines.extend([
            'Run on HOST as your user, outside Docker. Approval applies once.',
            'Working directory: ' + json.dumps(arguments.cwd),
            'Exact argument array: ' + json.dumps(arguments.argv),
            f'Timeout: {arguments.timeout_seconds} seconds',
        ])
    else:
        lines.extend([
            'Directory: ' + json.dumps(arguments.path),
            'Guest path: ' + json.dumps(arguments.guest_path),
            'Access: ' + ('read-write' if arguments.writable else 'read-only'),
            'Lifetime: ' + ('this launcher session' if arguments.scope == GrantScope.SESSION else 'permanent'),
            'Approval restarts Docker and resumes the saved agent session.',
        ])
    return lines


def wrapped_request_lines(request: HostRequest, width: int) -> list[str]:
    """Wrap the same escaped details for terminal popups and desktop dialogs."""
    lines = []
    for line in request_lines(request):
        lines.extend(textwrap.wrap(line, width, drop_whitespace=False) or [''])
    return lines


def display_request(request: HostRequest):
    print('\n' + '\n'.join(request_lines(request)))


def review_requests(workspace, watch=False):
    if not sys.stdin.isatty():
        raise ValueError('Review approvals interactively in a HOST terminal. Piped approvals are not accepted.')

    print('Agentbox host approvals. Nothing runs without a fresh approval. Ctrl-C to leave.')
    reviewed = False

    while True:
        try:
            pending = ask_host_server(workspace, {'operation': 'pending'})
        except (FileNotFoundError, ConnectionRefusedError):
            if not watch:
                print('No active launcher in this project.')
                return
            time.sleep(0.5)
            continue

        for request in pending:
            display_request(request)
            approved = input('Approve this request? [y/N] ').strip().lower() == 'y'

            status = ask_host_server(workspace, {
                'operation': 'decide',
                'request_id': request.request_id,
                'approved': approved,
            })
            print(f'Request {status.value}.')
            reviewed = True

        if pending:
            continue
        if not watch:
            if not reviewed:
                print('No pending requests. Use --watch to keep reviewing.')
            return

        time.sleep(0.5)
