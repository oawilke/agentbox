"""Two separate channels: guest requests over exec stdio, host approvals over a
private host-only Unix socket. The guest channel never accepts decisions.
"""
from contextlib import contextmanager
import json
import os
import select
import socket
import socketserver
import stat
import subprocess
import threading
import time

from .paths import find_executable, host_approval_directory
from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE


MAX_MESSAGE_BYTES = 256 * 1024
CONTROL_START_TIMEOUT_SECONDS = 15


def approval_socket(workspace):
    return host_approval_directory() / (workspace.key + '.sock')


def guest_request(requests, message, connection_closed=None):
    operation = message.get('operation')
    if operation == 'submit':
        return requests.submit(message.get('kind'), message.get('arguments'))
    if operation == 'status':
        return requests.status(message.get('request_id'))
    if operation == 'wait':
        return requests.wait(message.get('request_id'), connection_closed)
    raise ValueError('The guest may only submit requests or retrieve their results.')


class ApprovalServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Do not dump command arguments or output into a terminal traceback.
        pass


class ApprovalHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
            if len(line) > MAX_MESSAGE_BYTES:
                raise ValueError('Approval message too large.')
            message = json.loads(line)
            requests = self.server.requests
            if message.get('operation') == 'pending':
                result = requests.pending()
            elif message.get('operation') == 'grants':
                result = [
                    {'name': grant.name, 'folder': str(grant.folder), 'writable': grant.writable}
                    for grant in requests.grants()
                ]
            elif message.get('operation') == 'decide':
                result = requests.decide(message.get('request_id'), message.get('approved'))
            elif message.get('operation') == 'stop':
                requests.stop()
                result = {'status': 'stopping'}
            else:
                raise ValueError('Unknown host approval operation.')
            response = {'result': result}
        except (OSError, ValueError, TypeError, AttributeError) as error:
            response = {'error': str(error)}
        self.wfile.write(json.dumps(response).encode() + b'\n')


@contextmanager
def host_approval_server(requests):
    path = approval_socket(requests.workspace)
    path.parent.mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
            or stat.S_IMODE(directory.st_mode) != PRIVATE_DIRECTORY_MODE):
        raise ValueError('The host approval socket directory must be private and owned by you.')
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


def ask_host_server(workspace, message):
    return ask_host_server_by_key(workspace.key, message)


def ask_host_server_by_key(key, message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(310)
        connection.connect(str(host_approval_directory() / (key + '.sock')))
        connection.sendall(json.dumps(message).encode() + b'\n')
        with connection.makefile('rb') as reader:
            line = reader.readline(MAX_MESSAGE_BYTES + 1)
        if len(line) > MAX_MESSAGE_BYTES:
            raise ValueError('Host approval response too large.')
        response = json.loads(line)
        if 'error' in response:
            raise ValueError(response['error'])
        return response['result']


def wait_for_control(process):
    deadline = time.monotonic() + CONTROL_START_TIMEOUT_SECONDS
    output = bytearray()
    while b'\n' not in output:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
            raise ValueError('Timed out starting the guest host-tools bridge.')
        chunk = os.read(process.stdout.fileno(), 1)
        if not chunk or len(output) >= 1024:
            raise ValueError('The guest host-tools bridge did not start.')
        output.extend(chunk)
    if json.loads(output) != {'ready': True}:
        raise ValueError('Invalid host-tools readiness message.')


def serve_guest_requests(process, requests):
    connection_closed = threading.Event()
    response_lock = threading.Lock()
    slots = threading.BoundedSemaphore(16)

    def send(response):
        with response_lock:
            if connection_closed.is_set():
                return
            try:
                process.stdin.write(json.dumps(response).encode() + b'\n')
                process.stdin.flush()
            except (OSError, ValueError):
                connection_closed.set()
                requests.wake_waiters()

    def handle(message):
        try:
            result = guest_request(requests, message, connection_closed)
            response = {'id': message['id'], 'result': result}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            response = {'id': message.get('id') if isinstance(message, dict) else None, 'error': str(error)}
        try:
            send(response)
        finally:
            slots.release()

    try:
        while True:
            line = process.stdout.readline(MAX_MESSAGE_BYTES + 1)
            if not line or len(line) > MAX_MESSAGE_BYTES:
                return
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError('Expected a request object.')
            except (ValueError, TypeError):
                send({'id': None, 'error': 'Invalid host-tools request.'})
                continue
            if not slots.acquire(blocking=False):
                send({'id': message.get('id'), 'error': 'Too many concurrent host-tool calls.'})
                continue
            # A waiting tool must not block other requests on the same exec.
            threading.Thread(target=handle, args=(message,), daemon=True).start()
    finally:
        connection_closed.set()
        requests.wake_waiters()


@contextmanager
def guest_control(container_id, requests):
    process = subprocess.Popen(
        [find_executable('docker'), 'exec', '-i', container_id, 'node', '/opt/agentbox/runtime/control.mjs'],
        cwd='/', stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    thread = None
    try:
        wait_for_control(process)
        thread = threading.Thread(target=serve_guest_requests, args=(process, requests), daemon=True)
        thread.start()
        yield
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if thread:
            thread.join(timeout=1)
        process.stdout.close()
        process.stdin.close()
