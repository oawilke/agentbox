"""Host desktop approval dialogs for macOS, Linux, and Windows through WSL."""
from contextlib import contextmanager
import base64
import html
import json
import os
import shutil
import subprocess
import sys
import threading

from .approvals import watch_requests, wrapped_request_lines
from .paths import APP_DIRECTORY, find_executable


DIALOG_SCRIPT = (APP_DIRECTORY / 'runtime' / 'approve_macos.applescript').read_text()
WINDOWS_SCRIPT = (APP_DIRECTORY / 'runtime' / 'approve_windows.ps1').read_text()

MAX_DIALOG_LINES = 14
DIALOG_TEXT_WIDTH = 60


def dialog_backend():
    """Use an installed desktop tool; never install GUI dependencies implicitly."""
    if sys.platform == 'darwin':
        return 'macos', find_executable('osascript')
    if (os.environ.get('WSL_INTEROP') or os.environ.get('WSL_DISTRO_NAME')) and shutil.which('powershell.exe'):
        return 'windows', find_executable('powershell.exe')
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        raise ValueError('System approvals need a graphical desktop. Use terminal or popup mode instead.')
    for backend in ('zenity', 'kdialog'):
        if shutil.which(backend):
            return backend, find_executable(backend)
    raise ValueError('System approvals need Zenity or KDialog on Linux. Use terminal or popup mode instead.')


def dialog_command(backend, executable, content, kind):
    """Pass request text as data, outside AppleScript, PowerShell, and shell syntax."""
    if backend == 'macos':
        return [executable, '-e', DIALOG_SCRIPT, content, kind], None

    if backend == 'windows':
        encoded_script = base64.b64encode(WINDOWS_SCRIPT.encode('utf-16le')).decode('ascii')
        command = [executable, '-NoProfile', '-NonInteractive', '-STA', '-EncodedCommand', encoded_script]
        return command, json.dumps({'text': content, 'canApprove': kind == 'full'})

    if backend == 'zenity':
        label = 'Approve' if kind == 'full' else 'Review in terminal'
        command = [
            executable, '--question', '--title=Agentbox | HOST approval',
            '--no-markup', '--no-wrap', '--width=620', '--default-cancel',
            '--text=' + content, '--ok-label=' + label,
            '--cancel-label=Later', '--extra-button=Deny',
        ]
        return command, None

    if backend == 'kdialog':
        # A menu returns an explicit tag; CLI failures cannot look like approval.
        message = '<qt><pre>' + html.escape(content).replace('\\', '&#92;') + '</pre></qt>'
        command = [
            executable, '--title', 'Agentbox | HOST approval',
            '--default', 'deny', '--menu', message,
            'deny', 'Deny', 'later', 'Review later',
        ]
        if kind == 'full':
            command.extend(['approve', 'Approve once'])
        return command, None
    raise ValueError('Unknown system dialog backend.')


def dialog_choice(backend, code, output):
    """Normalize only recognized button results; cancellation and errors never approve."""
    output = output.strip()
    if backend in ('macos', 'windows'):
        return output if code == 0 and output in ('Approve', 'Deny') else None
    if backend == 'zenity':
        if code in (0, 1) and output == 'Deny':
            return 'Deny'
        return 'Approve' if code == 0 and not output else None
    if backend == 'kdialog':
        if code == 0:
            return {'approve': 'Approve', 'deny': 'Deny'}.get(output)
        return None
    return None


def dialog_content(request):
    """Keep full details visible; oversized requests cannot be approved in a dialog."""
    lines = wrapped_request_lines(request, DIALOG_TEXT_WIDTH)
    if len(lines) <= MAX_DIALOG_LINES:
        return '\n'.join(lines), 'full'
    return (
        'This request is too long to review in a system dialog.\n\n'
        'Review its full details in another HOST terminal from the same project:\n\n'
        'agentbox approvals\n\nNo action has been approved.',
        'short',
    )


class SystemApprovals:
    def __init__(self):
        self.backend, self.executable = dialog_backend()
        self.cancelled = threading.Event()
        self.process_lock = threading.Lock()
        self.process = None

    def show(self, requests, request_id):
        """Apply only an explicit button choice to the matching pending request."""
        pending = requests.pending(request_id)
        if not pending:
            return

        content, kind = dialog_content(pending[0])
        choice = self.ask(content, kind)
        if choice == 'Deny':
            approved = False
        elif choice == 'Approve' and kind == 'full':
            approved = True
        else:
            return

        try:
            requests.decide(request_id, approved, background=True)
        except ValueError:
            pass  # Another host reviewer may already have decided or the request expired.

    def ask(self, content, kind):
        """Show the platform dialog and wait for a button choice."""
        command, input_text = dialog_command(self.backend, self.executable, content, kind)

        with self.process_lock:
            if self.cancelled.is_set():
                return
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            process = self.process

        output, _ = process.communicate(input=input_text)
        with self.process_lock:
            self.process = None

        if self.cancelled.is_set():
            return None
        return dialog_choice(self.backend, process.returncode, output)

    def close(self):
        """Dismiss this launcher's dialog when its agent exits."""
        with self.process_lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()

    @contextmanager
    def watch(self, requests):
        with watch_requests(requests, self.show, self.cancelled, self.close):
            yield
