"""Optional host tmux popups. Neither tmux nor its input is exposed to the guest."""
from contextlib import contextmanager
import os
import re
import subprocess
import sys
import threading

from .approvals import watch_requests, wrapped_request_lines
from .host_bridge import ask_host_server
from .paths import APP_DIRECTORY
from .tmux import require_tmux


class ApprovalPopups:
    def __init__(self):
        self.tmux = require_tmux()
        self.pane = os.environ.get('TMUX_PANE', '')
        if not os.environ.get('TMUX') or not re.fullmatch(r'%[0-9]+', self.pane):
            raise ValueError('Could not identify the tmux pane for popup approvals.')
        if not self.active_client():
            raise ValueError('Popup approvals need exactly one tmux client viewing this pane.')

        self.cancelled = threading.Event()
        self.process_lock = threading.Lock()
        self.process = None
        self.client = None

    def command(self, *arguments):
        """Keep tmux diagnostics out of the agent's terminal display."""
        return subprocess.run(
            [self.tmux, *arguments], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=5, check=True,
        )

    def active_client(self):
        """Find the client showing this agent, without interrupting another pane."""
        clients = self.command('list-clients', '-F', '#{client_name}\t#{pane_id}').stdout.splitlines()
        matching = [line.split('\t')[0] for line in clients if line.endswith('\t' + self.pane)]
        return matching[0] if len(matching) == 1 else None

    def show(self, requests, request_id):
        """Wait for the agent's pane to be visible, then open one host-only popup."""
        while not self.cancelled.is_set():
            client = self.active_client()
            if client:
                break
            if self.cancelled.wait(0.5):
                return
        else:
            return

        command = [
            self.tmux, 'display-popup', '-E', '-c', client, '-t', self.pane,
            '-d', str(requests.workspace.control_directory) + '/',
            '-w', '90%', '-h', '80%', '-T', ' Agentbox | HOST approval ',
            '-e', f'PYTHONPATH={APP_DIRECTORY}/',
            sys.executable, '-B', '-m', 'core.main',
            'approvals', '--popup', request_id,
        ]

        with self.process_lock:
            if self.cancelled.is_set():
                return
            self.client = client
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            process = self.process

        return_code = process.wait()
        with self.process_lock:
            self.process = None
            self.client = None

        if return_code and not self.cancelled.is_set():
            self.command('display-message', '-t', self.pane,
                         'Agentbox popup closed without approval. Use agentbox approvals to review pending requests.')

    @contextmanager
    def watch(self, requests):
        """Keep one popup worker for the whole launch, including container restarts."""
        with watch_requests(requests, self.show, self.cancelled, self.close):
            yield

    def close(self):
        """Close only the popup currently owned by this launcher."""
        with self.process_lock:
            process, client = self.process, self.client
        if process is not None and process.poll() is None:
            try:
                self.command('display-popup', '-C', '-c', client)
            except (OSError, subprocess.SubprocessError):
                pass
            if process.poll() is None:
                process.terminate()


def draw_request(screen, visible_lines, answer, seen_end):
    """Render the visible part of the request and its approval prompt."""
    import curses

    height, width = screen.getmaxyx()
    screen.addnstr(0, 1, 'HOST operation | outside Docker', width - 2, curses.A_BOLD)

    for row, line in enumerate(visible_lines, start=2):
        screen.addnstr(row, 1, line, width - 2)

    prompt = f'Approve? [y/N]: {answer}' if seen_end else 'Scroll to the end before approving.'
    screen.addnstr(height - 3, 1, 'Up/Down, PgUp/PgDn: scroll | Esc: review later', width - 2)
    screen.addnstr(height - 2, 1, prompt, width - 2, curses.A_BOLD)


def choose_approval(screen, request):
    """Show the complete escaped request and require an explicit confirmation."""
    import curses

    try:
        curses.curs_set(0)
    except curses.error:
        pass
    curses.flushinp()

    offset = 0
    answer = ''
    seen_end = False

    while True:
        height, width = screen.getmaxyx()
        screen.erase()

        if height < 10 or width < 40:
            screen.addnstr(0, 0, 'Enlarge the terminal, or Esc to review later.', max(0, width - 1))
            screen.refresh()
            if screen.get_wch() == '\x1b':
                return None
            continue

        lines = wrapped_request_lines(request, width - 4)
        body_height = height - 6
        offset = min(offset, max(0, len(lines) - body_height))
        seen_end = seen_end or offset + body_height >= len(lines)

        draw_request(screen, lines[offset:offset + body_height], answer, seen_end)
        screen.refresh()

        key = screen.get_wch()
        if key == '\x1b':
            return None
        if key in ('\n', '\r', curses.KEY_ENTER):
            return answer == 'y' and seen_end

        if key in ('y', 'Y') and seen_end:
            answer = 'y'
        elif key in (curses.KEY_DOWN, 'j'):
            offset += 1
        elif key in (curses.KEY_UP, 'k'):
            offset = max(0, offset - 1)
        elif key == curses.KEY_NPAGE:
            offset += body_height
        elif key == curses.KEY_PPAGE:
            offset = max(0, offset - body_height)
        elif key == curses.KEY_END:
            offset = len(lines)
        elif key == curses.KEY_HOME:
            offset = 0
        elif key != curses.KEY_RESIZE:
            answer = ''


def review_popup(workspace, request_id):
    """Read one host request, then return focus while its approved action completes."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError('Popup approvals require an interactive host terminal.')
    import curses

    pending = ask_host_server(workspace, {'operation': 'pending', 'request_id': request_id})
    if not pending:
        return
    try:
        approved = curses.wrapper(choose_approval, pending[0])
    except curses.error as error:
        raise ValueError('Could not draw the approval popup. Review with agentbox approvals instead.') from error

    if approved is None:
        return
    ask_host_server(workspace, {
        'operation': 'decide', 'request_id': request_id, 'approved': approved, 'background': True,
    })
