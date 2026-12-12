"""Forward Codex's browser callback into its independent container login."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import sys
import threading
import time

from .paths import APP_DIRECTORY, find_executable
from .processes import read_ready_line, stop_process


CODEX_LOGIN_PORT = 1455
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
RESPONSE_HEADERS = {'content-type', 'location'}

# The callback URL travels through stdin, never the process list or a log.
# No browser cookies or host request headers cross into the container.
GUEST_REQUEST = (APP_DIRECTORY / 'runtime' / 'login_callback.py').read_text()

# Inspect Linux's listener table without opening probe connections to Codex.
GUEST_LOGIN_WATCH = (APP_DIRECTORY / 'runtime' / 'login_watch.py').read_text()


class LoginCallbackServer(ThreadingHTTPServer):
    """Keep callback work bounded and cancel active Docker execs on exit."""

    daemon_threads = True

    def __init__(self, container_id, port):
        self.container_id = container_id
        self.docker = find_executable('docker')
        self.slots = threading.BoundedSemaphore(8)
        self.stopping = threading.Event()
        self.process_lock = threading.Lock()
        self.processes = set()
        super().__init__(('127.0.0.1', port), LoginCallbackHandler)

    def verify_request(self, request, client_address):
        return self.slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(120)
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def forward(self, path):
        """Fetch one guest callback without following its browser redirects."""
        with self.process_lock:
            if self.stopping.is_set():
                raise OSError('Login forwarding has stopped')

            command = [
                self.docker, 'exec', '-i', self.container_id,
                'python3', '-I', '-c', GUEST_REQUEST, str(self.server_port),
            ]
            process = subprocess.Popen(
                command,
                cwd='/',
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.processes.add(process)

        try:
            output, _ = process.communicate(path.encode('ascii'), timeout=115)
            if process.returncode:
                raise OSError('Guest callback is unavailable')

            metadata, body = output.split(b'\n', 1)
            if len(metadata) > 65536 or len(body) > MAX_RESPONSE_BYTES:
                raise ValueError('Login response too large')
            status, headers = json.loads(metadata)
            return status, headers, body
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate()
            with self.process_lock:
                self.processes.discard(process)

    def server_close(self):
        self.stopping.set()
        with self.process_lock:
            processes = list(self.processes)

        # Codex can exit just as the browser's final response is being copied.
        deadline = time.monotonic() + 2
        for process in processes:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
        super().server_close()


class LoginCallbackHandler(BaseHTTPRequestHandler):
    """Proxy only GET callbacks; suppress URLs containing sign-in secrets."""

    def log_message(self, *_):
        pass

    def do_GET(self):
        if len(self.path) > 8192 or not self.path.startswith('/'):
            self.send_error(400, 'Invalid callback path')
            return

        try:
            status, headers, body = self.server.forward(self.path)
            self.send_response_only(status)
            for name, value in headers:
                if name.lower() in RESPONSE_HEADERS:
                    self.send_header(name, value)

            # A guest response must not set host browser cookies or run scripts
            # against services on the host's loopback interface.
            self.send_header(
                'Content-Security-Policy',
                "default-src 'none'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(body)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.send_error(502, 'Container login callback unavailable; retry the browser callback.')


@contextmanager
def forward_login_callback(container_id, port=CODEX_LOGIN_PORT):
    """Expose one loopback-only callback until the login command exits."""
    try:
        server = LoginCallbackServer(container_id, port)
    except OSError as error:
        raise ValueError(f'Cannot forward login on 127.0.0.1:{port}. '
                         'Close any other login using that port and retry.') from error

    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
    thread.start()
    print('Agentbox: open the login URL in your host browser. Choose the account for this project; '
          'credentials stay in its container profile.', file=sys.stderr)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def follow_login_listener(process, container_id, stopped):
    """Forward while Codex needs a callback; retry if another login owns the port."""
    with ExitStack() as callback:
        monitor_listener(process.stdout, container_id, stopped, callback)

    if not stopped.is_set():
        print(
            'Agentbox: login callback monitoring stopped; restart Agentbox before signing in.',
            file=sys.stderr,
        )


def monitor_listener(states, container_id, stopped, callback):
    """Match the lifetime of the host callback to the guest listener."""
    forwarding = False
    reported_busy = False

    for state in states:
        if stopped.is_set():
            return

        if state == b'idle\n':
            callback.close()
            forwarding = False
            reported_busy = False
            continue

        if state != b'listening\n' or forwarding:
            continue

        try:
            callback.enter_context(forward_login_callback(container_id))
            forwarding = True
            reported_busy = False
        except ValueError as error:
            if not reported_busy:
                print(f'Agentbox: {error} Forwarding will retry while login is pending.', file=sys.stderr)
                reported_busy = True


@contextmanager
def forward_codex_logins(container_id):
    """Cover both explicit login and sign-in during interactive Codex setup."""
    command = [
        find_executable('docker'), 'exec', container_id,
        'python3', '-I', '-u', '-c', GUEST_LOGIN_WATCH, str(CODEX_LOGIN_PORT),
    ]
    process = subprocess.Popen(
        command,
        cwd='/',
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )

    stopped = threading.Event()
    thread = None
    try:
        ready = read_ready_line(
            process, timeout=15, maximum=1024,
            description='container login callback monitor',
        )
        if ready != b'ready\n':
            raise ValueError('Could not start container login callback monitoring.')

        thread = threading.Thread(
            target=follow_login_listener,
            args=(process, container_id, stopped),
            daemon=True,
        )
        thread.start()
        yield
    finally:
        stopped.set()
        stop_process(process)
        if thread:
            thread.join()
        process.stdout.close()
