"""In-memory host requests. Only the separate host approval UI can authorize them.

No command requests, approvals, or output are written to disk. Only permanent
directory grants use the workspace's normal saved symlinks.
"""
from dataclasses import replace
from pathlib import Path
import subprocess
import threading
import time

from .host_commands import execute_host_command, kill_command
from .paths import validate_link_name
from .request import (
    CommandArguments,
    DirectoryArguments,
    DirectoryResult,
    GrantScope,
    HostRequest,
    RequestArguments,
    RequestFailure,
    RequestKind,
    RequestResult,
    RequestStatus,
)
from .workspace import Grant, Workspace


MAX_REQUESTS = 100
REQUEST_LIFETIME_SECONDS = 15 * 60


def text_argument(arguments, name, maximum=8192):
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or '\0' in value:
        raise ValueError(f'Invalid {name}.')
    return value


def validate_request(workspace: Workspace, kind: RequestKind, arguments: dict) -> RequestArguments:
    """Turn untrusted tool input into immutable arguments before review."""
    if not isinstance(arguments, dict):
        raise ValueError('Expected request arguments.')

    reason = text_argument(arguments, 'reason', maximum=2000)
    if kind == RequestKind.DIRECTORY:
        return validate_directory(workspace, arguments, reason)
    return validate_command(workspace, arguments, reason)


def validate_directory(workspace: Workspace, arguments: dict, reason: str) -> DirectoryArguments:
    if arguments.keys() - {'path', 'name', 'writable', 'scope', 'reason'}:
        raise ValueError('Unexpected directory request fields.')

    folder = Path(text_argument(arguments, 'path')).expanduser()
    if not folder.is_absolute():
        folder = workspace.control_directory / folder
    folder = workspace.validate_grant_folder(folder.resolve(strict=True))

    name = validate_link_name(arguments.get('name', folder.name))
    scope = GrantScope(arguments.get('scope', GrantScope.SESSION))
    writable = arguments.get('writable', False)
    if type(writable) is not bool:
        raise ValueError('Expected a boolean for writable.')

    return DirectoryArguments(str(folder), name, writable, scope, reason)


def validate_command(workspace: Workspace, arguments: dict, reason: str) -> CommandArguments:
    if arguments.keys() - {'argv', 'cwd', 'timeout_seconds', 'reason'}:
        raise ValueError('Unexpected command request fields. Command approvals are always single-use.')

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

    return CommandArguments(tuple(argv), str(cwd), timeout, reason)


class HostRequests:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.requests: dict[str, HostRequest] = {}
        self.temporary_grants: dict[str, Grant] = {}
        self.restart_message = None
        self.stopping = False
        self.commands = set()

        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)

    def submit(self, kind: str, arguments: dict, *, connection_closed=None) -> str:
        validated = validate_request(self.workspace, RequestKind(kind), arguments)

        with self.lock:
            if self.stopping:
                raise ValueError('This Agentbox launch has ended.')
            if connection_closed is not None and connection_closed.is_set():
                raise ValueError('The guest connection has ended.')
            if len(self.requests) >= MAX_REQUESTS:
                raise ValueError('Too many outstanding requests. Wait for in-flight calls to finish.')

            request = HostRequest(validated)
            self.requests[request.request_id] = request
            self.changed.notify_all()
            return request.request_id

    def expire_requests(self):
        cutoff = time.time() - REQUEST_LIFETIME_SECONDS
        for request in self.requests.values():
            if request.status == RequestStatus.PENDING and request.created_at <= cutoff:
                request.status = RequestStatus.EXPIRED

    def _next_pending(self, request_id=None, skip=()):
        """Find one request to review. The caller holds the queue lock."""
        self.expire_requests()
        for request in self.requests.values():
            if request.status != RequestStatus.PENDING or request.request_id in skip:
                continue
            if request_id is None or request.request_id == request_id:
                return request
        return None

    def pending(self, request_id=None) -> list[HostRequest]:
        """Send a single snapshot so large requests fit on the approval socket."""
        with self.lock:
            request = self._next_pending(request_id)
            return [replace(request)] if request else []

    def wait_for_pending(self, already_shown, cancelled):
        """Wake the host popup worker for a new request without polling."""
        with self.changed:
            while not (self.stopping or cancelled.is_set()):
                request = self._next_pending(skip=already_shown)
                if request:
                    return request.request_id

                self.changed.wait()
        return None

    def wait(self, request_id, connection_closed=None) -> HostRequest:
        """Return the final result when a decision/execution wakes this waiter.

        No status polling is needed. The timed wait only handles approval expiry;
        running commands notify us when they finish or the launch is stopped.
        """
        with self.changed:
            while True:
                if self.stopping:
                    raise ValueError('This Agentbox launch has ended.')
                if connection_closed is not None and connection_closed.is_set():
                    raise ValueError('The guest connection ended before result delivery.')

                self.expire_requests()
                request = self.requests.get(request_id)
                if request is None:
                    raise ValueError('Unknown request or result already delivered.')
                if request.status not in (RequestStatus.PENDING, RequestStatus.RUNNING):
                    return self.requests.pop(request_id)

                remaining = None
                if request.status == RequestStatus.PENDING:
                    remaining = max(0, request.created_at + REQUEST_LIFETIME_SECONDS - time.time())
                self.changed.wait(timeout=remaining)

    def disconnect_guest(self, connection_closed):
        """Only one guest runs at a time. Grants survive restarts, requests do not."""
        with self.changed:
            if connection_closed.is_set():
                return

            connection_closed.set()
            self.requests.clear()
            self.changed.notify_all()

    def wake_waiters(self):
        with self.changed:
            self.changed.notify_all()

    def decide(self, request_id, approved, background=False) -> RequestStatus:
        if type(approved) is not bool or type(background) is not bool:
            raise ValueError('Approval must be an explicit yes or no.')

        with self.lock:
            self.expire_requests()
            request = self.requests.get(request_id)
            if self.stopping or not request or request.status != RequestStatus.PENDING:
                raise ValueError('This request is no longer awaiting approval.')

            # Consume approval before doing anything. A second decision cannot
            # execute the same request again, including after an execution error.
            request.status = RequestStatus.RUNNING if approved else RequestStatus.DENIED
            self.changed.notify_all()

        if not approved:
            return RequestStatus.DENIED

        if background:
            # The popup can close immediately; the original agent tool receives the result.
            threading.Thread(target=self.complete_approval, args=(request,), daemon=True).start()
            return RequestStatus.RUNNING
        return self.complete_approval(request)

    def complete_approval(self, request: HostRequest) -> RequestStatus:
        """Perform an already-consumed approval, preserving single-use semantics."""
        try:
            if isinstance(request.arguments, CommandArguments):
                result = execute_host_command(request.arguments, self.command_started, self.command_finished)
                self.finish(request, RequestStatus.COMPLETED, result)
            else:
                self.approve_directory(request, request.arguments)
        except subprocess.SubprocessError:
            failure = RequestFailure('Docker could not apply the directory change.')
            self.finish(request, RequestStatus.FAILED, failure)
        except (OSError, RuntimeError, ValueError) as error:
            # On Python 3.9–3.12 a symlink loop raises RuntimeError during resolution.
            self.finish(request, RequestStatus.FAILED, RequestFailure(str(error)))
        return request.status

    def finish(self, request: HostRequest, status: RequestStatus, result: RequestResult):
        with self.lock:
            request.status = status
            request.result = result
            self.changed.notify_all()

    def command_started(self, process):
        with self.lock:
            if self.stopping:
                kill_command(process)
            self.commands.add(process)

    def command_finished(self, process):
        with self.lock:
            self.commands.discard(process)

    def _revalidate_folder(self, folder: Path) -> None:
        """A path may have changed since the guest requested it."""
        if folder.resolve(strict=True) != folder:
            raise ValueError('The directory target changed. Request access again.')
        self.workspace.validate_grant_folder(folder)

    def grants(self):
        with self.lock:
            grants = list(self.temporary_grants.values())

        for grant in grants:
            self._revalidate_folder(grant.folder)
        return grants

    def all_grants(self, saved=None):
        # A session-only write upgrade can override a saved read-only grant.
        # When this launcher ends, the saved read-only grant remains unchanged.
        if saved is None:
            saved = self.workspace.grants()

        by_name = {grant.name: grant for grant in saved}
        for grant in self.grants():
            by_name[grant.name] = grant
        return list(by_name.values())

    def approve_directory(self, request: HostRequest, arguments: DirectoryArguments):
        """Recheck the target and apply one grant while the mount set is locked."""
        grant = Grant(arguments.name, Path(arguments.path), arguments.writable)

        with self.workspace.lock():
            with self.lock:
                if self.stopping:
                    raise ValueError('This Agentbox launch has ended.')

            self._revalidate_folder(grant.folder)
            changed = self.apply_grant(grant, arguments.scope)
            if changed:
                mode = 'read-write' if grant.writable else 'read-only'
                message = (
                    f'Access approved to {arguments.guest_path} ({mode}). '
                    'Agentbox restarted with this directory mounted. Continue the previous task; '
                    'do not request more directories for routine project exploration.'
                )
                with self.lock:
                    self.restart_message = message

            result = DirectoryResult(arguments.guest_path, restart_required=changed)
            self.finish(request, RequestStatus.APPROVED, result)

    def apply_grant(self, grant: Grant, scope: GrantScope) -> bool:
        """Return whether the requested access requires a container restart."""
        saved = self.workspace.grants()
        active = self.all_grants(saved)
        self.workspace.validate_grant_change(grant, active)

        # A temporary share cannot satisfy a request for permanent access.
        existing = saved if scope == GrantScope.PERMANENT else active
        if any(other.covers(grant) for other in existing):
            return False

        if scope == GrantScope.SESSION:
            self.workspace.stop(quiet=True)
            with self.lock:
                self.temporary_grants[grant.name] = grant
            return True

        self.workspace.allow(
            grant.name, grant.folder, grant.writable,
            announce=False, resume_session=True,
        )

        # Keep a temporary write upgrade when saving read-only access.
        with self.lock:
            temporary = self.temporary_grants.get(grant.name)
            if temporary and grant.covers(temporary):
                del self.temporary_grants[grant.name]
        return True

    def acknowledge_mounted_grants(self):
        # Called under the workspace lock after a container is created. Grants
        # approved between two container runs are already in this new mount set.
        with self.lock:
            self.restart_message = None

    def take_restart(self):
        # A grant approver holds this same workspace lock until both the mount
        # change and restart message are ready. Never restart on partial state.
        with self.workspace.lock(), self.lock:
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
            self.requests.clear()
            self.temporary_grants.clear()
