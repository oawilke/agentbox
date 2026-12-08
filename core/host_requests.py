"""In-memory host requests. Only the separate host approval UI can authorize them.

No command requests, approvals, or output are written to disk. Only permanent
directory grants use the workspace's normal saved symlinks.
"""
from copy import deepcopy
from pathlib import Path
import threading
import time
import uuid

from .host_commands import execute_host_command, kill_command
from .paths import folders_overlap, validate_link_name
from .workspace import Grant, Workspace


MAX_REQUESTS = 100
REQUEST_LIFETIME_SECONDS = 15 * 60


def text_argument(arguments, name, maximum=8192):
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or '\0' in value:
        raise ValueError(f'Invalid {name}.')
    return value


def validate_request(workspace: Workspace, kind: str, arguments: dict) -> dict:
    if not isinstance(arguments, dict):
        raise ValueError('Expected request arguments.')
    reason = text_argument(arguments, 'reason', maximum=2000)
    if kind == 'directory':
        allowed = {'path', 'name', 'writable', 'scope', 'reason'}
        folder = Path(text_argument(arguments, 'path')).expanduser()
        if not folder.is_absolute():
            folder = workspace.control_directory / folder
        folder = workspace.validate_grant_folder(folder.resolve(strict=True))
        name = validate_link_name(arguments.get('name', folder.name))
        writable = arguments.get('writable', False)
        scope = arguments.get('scope', 'session')
        if type(writable) is not bool or scope not in ('session', 'permanent'):
            raise ValueError('Choose read/write access and session or permanent scope.')
        validated = {'path': str(folder), 'name': name, 'writable': writable, 'scope': scope, 'reason': reason}
    elif kind == 'command':
        allowed = {'argv', 'cwd', 'timeout_seconds', 'reason'}
        argv = arguments.get('argv')
        if not isinstance(argv, list) or not 1 <= len(argv) <= 128:
            raise ValueError('Provide a nonempty argv array.')
        if any(not isinstance(value, str) or '\0' in value or len(value) > 8192 for value in argv):
            raise ValueError('Invalid command argument.')
        if not argv[0] or sum(map(len, argv)) > 64 * 1024:
            raise ValueError('Invalid or excessively long command.')
        cwd = Path(arguments['cwd']).expanduser() if 'cwd' in arguments else workspace.host_command_root()
        if not cwd.is_absolute():
            raise ValueError('Use an absolute host working directory, or omit cwd for the configured root.')
        cwd = cwd.resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError('Host working directory does not exist.')
        timeout = arguments.get('timeout_seconds', 60)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise ValueError('Command timeout must be between 1 and 300 seconds.')
        validated = {'argv': argv, 'cwd': str(cwd), 'timeout_seconds': timeout, 'reason': reason}
    else:
        raise ValueError('Unknown host request type.')
    if set(arguments) - allowed:
        raise ValueError('Unexpected host request fields. Command approvals are always single-use.')
    return validated


class HostRequests:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.requests = {}
        self.temporary_grants = []
        self.restart_message = None
        self.closed = False
        self.stopping = False
        self.commands = set()
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)

    def submit(self, kind, arguments):
        arguments = validate_request(self.workspace, kind, arguments)
        with self.lock:
            if self.closed or self.stopping:
                raise ValueError('This Agentbox launch has ended.')
            if len(self.requests) >= MAX_REQUESTS:
                raise ValueError('Too many outstanding requests. Wait for in-flight calls to finish.')
            request_id = uuid.uuid4().hex
            self.requests[request_id] = {
                'request_id': request_id, 'kind': kind, 'arguments': arguments,
                'status': 'pending', 'created_at': time.time(),
            }
        return {
            'request_id': request_id, 'status': 'pending',
            'message': 'Awaiting a person in a separate HOST terminal: agentbox approvals --watch. '
                       'Do not run that command inside Docker. The original tool call waits and returns the result automatically.',
        }

    def expire_requests(self):
        for request in self.requests.values():
            if request['status'] == 'pending' and time.time() - request['created_at'] >= REQUEST_LIFETIME_SECONDS:
                request['status'] = 'expired'

    def pending(self):
        with self.lock:
            self.expire_requests()
            # Review one at a time: even large argument arrays stay within the
            # host socket message limit, and each gets a separate human choice.
            for request in self.requests.values():
                if request['status'] == 'pending':
                    return [deepcopy(request)]
            return []

    def status(self, request_id):
        with self.lock:
            self.expire_requests()
            request = self.requests.get(request_id)
            if request is None:
                raise ValueError('Unknown request or result already delivered.')
            result = deepcopy(request)
            # Deliver a finished result once, then discard it. It is not a rule
            # that can authorize another invocation, even an identical command.
            if result['status'] not in ('pending', 'running'):
                del self.requests[request_id]
            return result

    def wait(self, request_id, connection_closed=None):
        """Return the final result when a decision/execution wakes this waiter.

        No status polling is needed. The timed wait only handles approval expiry;
        running commands notify us when they finish or the launch is stopped.
        """
        with self.changed:
            while True:
                if self.closed or self.stopping:
                    raise ValueError('This Agentbox launch has ended.')
                if connection_closed is not None and connection_closed.is_set():
                    raise ValueError('The guest connection ended before result delivery.')
                self.expire_requests()
                request = self.requests.get(request_id)
                if request is None:
                    raise ValueError('Unknown request or result already delivered.')
                if request['status'] not in ('pending', 'running'):
                    result = deepcopy(request)
                    del self.requests[request_id]
                    return result
                remaining = None
                if request['status'] == 'pending':
                    remaining = max(0, request['created_at'] + REQUEST_LIFETIME_SECONDS - time.time())
                self.changed.wait(timeout=remaining)

    def wake_waiters(self):
        with self.changed:
            self.changed.notify_all()

    def decide(self, request_id, approved):
        if type(approved) is not bool:
            raise ValueError('Approval must be an explicit yes or no.')
        with self.lock:
            self.expire_requests()
            request = self.requests.get(request_id)
            if self.closed or self.stopping or not request or request['status'] != 'pending':
                raise ValueError('This request is no longer awaiting approval.')
            # Consume approval before doing anything. A second decision cannot
            # execute the same request again, including after an execution error.
            request['status'] = 'running' if approved else 'denied'
            self.changed.notify_all()
        if not approved:
            return {'status': 'denied'}
        try:
            if request['kind'] == 'command':
                result = execute_host_command(request['arguments'], self.command_started, self.command_finished)
                self.finish(request, 'completed', result)
            else:
                self.approve_directory(request)
        except (OSError, ValueError) as error:
            self.finish(request, 'failed', {'message': str(error)})
        return {'status': request['status']}

    def finish(self, request, status, result):
        with self.lock:
            request['status'] = status
            request['result'] = result
            self.changed.notify_all()

    def command_started(self, process):
        with self.lock:
            if self.closed or self.stopping:
                kill_command(process)
            self.commands.add(process)

    def command_finished(self, process):
        with self.lock:
            self.commands.discard(process)

    def grants(self):
        with self.lock:
            grants = list(self.temporary_grants)
        for grant in grants:
            if grant.folder.resolve(strict=True) != grant.folder:
                raise ValueError('An approved directory target changed. Request access again.')
            self.workspace.validate_grant_folder(grant.folder)
        return grants

    def all_grants(self):
        # A session-only write upgrade can override a saved read-only grant.
        # When this launcher ends, the saved read-only grant remains unchanged.
        by_name = {grant.name: grant for grant in self.workspace.grants()}
        for grant in self.grants():
            by_name[grant.name] = grant
        return list(by_name.values())

    def approve_directory(self, request):
        arguments = request['arguments']
        folder = Path(arguments['path'])
        if folder.resolve(strict=True) != folder:
            raise ValueError('The requested directory target changed. Request access again.')
        self.workspace.validate_grant_folder(folder)
        grant = Grant(arguments['name'], folder, arguments['writable'])
        with self.workspace.lock():
            with self.lock:
                if self.closed or self.stopping:
                    raise ValueError('This Agentbox launch has ended.')
            saved = self.workspace.grants()
            existing = self.all_grants()
            for other in existing:
                if other.name == grant.name and other.folder == folder:
                    continue
                if other.name == grant.name or folders_overlap(other.folder, folder):
                    raise ValueError('Grant overlaps existing access. Use distinct folders and names.')
            if folders_overlap(self.workspace.control_directory, folder):
                raise ValueError('This directory would expose Agentbox’s host-only control directory.')
            scope_grants = saved if arguments['scope'] == 'permanent' else existing
            for other in scope_grants:
                if other.name == grant.name and other.folder == folder and (other.writable or not grant.writable):
                    self.finish(request, 'approved', {'path': '/linked/' + grant.name, 'restart_required': False})
                    return
            if arguments['scope'] == 'permanent':
                self.workspace.allow(grant.name, folder, grant.writable, announce=False)
                with self.lock:
                    self.temporary_grants = [
                        other for other in self.temporary_grants
                        if other.name != grant.name or (other.writable and not grant.writable)
                    ]
            else:
                self.workspace.stop(quiet=True)
                with self.lock:
                    self.temporary_grants = [other for other in self.temporary_grants if other.name != grant.name]
                    self.temporary_grants.append(grant)
            message = f'Access approved to /linked/{grant.name} ({"read-write" if grant.writable else "read-only"}). '
            message += 'Agentbox restarted with this directory mounted. Continue the previous task; '
            message += 'do not request more directories for routine project exploration.'
            with self.lock:
                self.restart_message = message
            self.finish(request, 'approved', {'path': '/linked/' + grant.name, 'restart_required': True})

    def acknowledge_mounted_grants(self):
        # Called under the workspace lock after a container is created. Grants
        # approved between two container runs are already in this new mount set.
        with self.lock:
            self.restart_message = None

    def take_restart(self):
        # A grant approver holds this same workspace lock until both the mount
        # change and restart message are ready. Never restart on partial state.
        with self.workspace.lock():
            with self.lock:
                message = None if self.stopping else self.restart_message
                self.restart_message = None
                return message

    def stop(self):
        with self.lock:
            self.stopping = True
            for process in self.commands:
                kill_command(process)
            self.changed.notify_all()

    def close(self):
        self.stop()
        with self.lock:
            self.closed = True
            self.requests.clear()
            self.temporary_grants.clear()
