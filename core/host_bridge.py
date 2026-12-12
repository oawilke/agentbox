"""Two separate channels: guest requests over exec stdio, host approvals over a
private host-only Unix socket. The guest channel never accepts decisions.
"""
from contextlib import contextmanager
import json
import os
import socket
import socketserver
import stat
import subprocess
import threading

from .paths import find_executable, host_approval_directory
from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE
from .processes import read_ready_line, stop_process
from .request import HostRequest, RequestStatus


MAX_MESSAGE_BYTES = 256 * 1024
CONTROL_START_TIMEOUT_SECONDS = 15
# A foreground decision can wait for a five-minute host command.
APPROVAL_TIMEOUT_SECONDS = 310


def approval_socket(workspace):
    return host_approval_directory() / (workspace.key + '.sock')


def prepare_approval_directory():
    """Prepare private host runtime storage that may never be granted to a guest."""
    path = host_approval_directory()
    path.mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)

    directory = path.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or directory.st_uid != os.getuid()
        or stat.S_IMODE(directory.st_mode) != PRIVATE_DIRECTORY_MODE
    ):
        raise ValueError('The host approval socket directory must be private and owned by you.')
    return path


def guest_request(requests, message, connection_closed=None):
    operation = message.get('operation')

    if operation == 'submit':
        request_id = requests.submit(
            message.get('kind'), message.get('arguments'), connection_closed=connection_closed,
        )
        return {
            'request_id': request_id,
            'status': RequestStatus.PENDING,
            'message': (
                'Awaiting a person in the HOST approval popup, or a separate HOST terminal: '
                'agentbox approvals --watch. Do not run that command inside Docker. '
                'The original tool call waits and returns the result automatically.'
            ),
        }

    if operation == 'wait':
        return requests.wait(message.get('request_id'), connection_closed).to_wire()

    raise ValueError('The guest may only submit requests or retrieve their results.')


class ApprovalServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Do not dump command arguments or output into a terminal traceback.
        pass


def host_request(requests, message):
    """Dispatch operations available only on the private host socket."""
    operation = message.get('operation')

    if operation == 'pending':
        pending = requests.pending(message.get('request_id'))
        return [request.to_wire() for request in pending]

    if operation == 'grants':
        return [
            {'name': grant.name, 'folder': str(grant.folder), 'writable': grant.writable}
            for grant in requests.grants()
        ]

    if operation == 'decide':
        status = requests.decide(
            message.get('request_id'),
            message.get('approved'),
            background=message.get('background', False),
        )
        return {'status': status}

    if operation == 'stop':
        requests.stop()
        return {'status': 'stopping'}

    raise ValueError('Unknown host approval operation.')


class ApprovalHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
            if len(line) > MAX_MESSAGE_BYTES:
                raise ValueError('Approval message too large.')

            result = host_request(self.server.requests, json.loads(line))
            response = {'result': result}
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
            response = {'error': str(error)}

        self.wfile.write(json.dumps(response).encode() + b'\n')


@contextmanager
def host_approval_server(requests):
    prepare_approval_directory()
    path = approval_socket(requests.workspace)
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise ValueError(f'Expected an approval socket, not an ordinary file: {path}')
        path.unlink()

    server = ApprovalServer(str(path), ApprovalHandler)
    os.chmod(path, PRIVATE_FILE_MODE)
    server.requests = requests

    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
    thread.start()
    try:
        yield
    finally:
        requests.close()
        server.shutdown()
        server.server_close()
        thread.join()
        path.unlink(missing_ok=True)


def ask_host_server(workspace, message, timeout=APPROVAL_TIMEOUT_SECONDS):
    """Send one host operation and decode its response after closing the socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(approval_socket(workspace)))
        connection.sendall(json.dumps(message).encode() + b'\n')

        with connection.makefile('rb') as reader:
            line = reader.readline(MAX_MESSAGE_BYTES + 1)

    if len(line) > MAX_MESSAGE_BYTES:
        raise ValueError('Host approval response too large.')

    response = json.loads(line)
    if 'error' in response:
        raise ValueError(response['error'])

    result = response['result']
    if message['operation'] == 'pending':
        return [HostRequest.from_pending(record) for record in result]
    if message['operation'] == 'decide':
        return RequestStatus(result['status'])
    return result


def wait_for_control(process):
    """Validate the bridge handshake before accepting guest requests."""
    output = read_ready_line(process, timeout=CONTROL_START_TIMEOUT_SECONDS, maximum=1024,
                             description='guest host-tools bridge')
    if json.loads(output) != {'ready': True}:
        raise ValueError('Invalid host-tools readiness message.')


class GuestConnection:
    """One Docker exec stream shared by concurrent host-tool calls."""

    def __init__(self, process, requests):
        self.process = process
        self.requests = requests
        self.closed = threading.Event()
        self.response_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(16)

    def serve(self):
        try:
            while True:
                line = self.process.stdout.readline(MAX_MESSAGE_BYTES + 1)
                if not line or len(line) > MAX_MESSAGE_BYTES:
                    return

                self.dispatch(line)
        finally:
            self.close()

    def dispatch(self, line):
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError('Expected a request object.')
        except (ValueError, TypeError):
            self.send({'id': None, 'error': 'Invalid host-tools request.'})
            return

        if not self.slots.acquire(blocking=False):
            self.send({'id': message.get('id'), 'error': 'Too many concurrent host-tool calls.'})
            return

        # A waiting tool must not block other requests on the same exec.
        threading.Thread(target=self.handle, args=(message,), daemon=True).start()

    def handle(self, message):
        try:
            message_id = message['id']
            result = guest_request(self.requests, message, self.closed)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.send({'id': message.get('id'), 'error': str(error)})
        else:
            self.send({'id': message_id, 'result': result})
        finally:
            self.slots.release()

    def send(self, response):
        with self.response_lock:
            if self.closed.is_set():
                return

            try:
                self.process.stdin.write(json.dumps(response).encode() + b'\n')
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.close()

    def close(self):
        self.requests.disconnect_guest(self.closed)


@contextmanager
def guest_control(container_id, requests):
    process = subprocess.Popen(
        [find_executable('docker'), 'exec', '-i', container_id, 'node', '/opt/agentbox/runtime/control.mjs'],
        cwd='/', stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )

    connection = GuestConnection(process, requests)
    thread = None
    try:
        wait_for_control(process)
        thread = threading.Thread(target=connection.serve, daemon=True)
        thread.start()
        yield
    finally:
        connection.close()
        stop_process(process)
        if thread:
            thread.join(timeout=1)
        process.stdout.close()
        process.stdin.close()
