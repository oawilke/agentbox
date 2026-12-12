"""Host approval records and their JSON representation."""
from dataclasses import asdict, dataclass, field
from enum import Enum
import time
from typing import Optional, Union
import uuid


class RequestKind(str, Enum):
    COMMAND = 'command'
    DIRECTORY = 'directory'


class RequestStatus(str, Enum):
    PENDING = 'pending'
    RUNNING = 'running'
    APPROVED = 'approved'
    DENIED = 'denied'
    COMPLETED = 'completed'
    FAILED = 'failed'
    EXPIRED = 'expired'


class GrantScope(str, Enum):
    SESSION = 'session'
    PERMANENT = 'permanent'


@dataclass(frozen=True)
class CommandArguments:
    argv: tuple[str, ...]
    cwd: str
    timeout_seconds: int
    reason: str


@dataclass(frozen=True)
class DirectoryArguments:
    path: str
    name: str
    writable: bool
    scope: GrantScope
    reason: str

    @property
    def guest_path(self) -> str:
        return f'/linked/{self.name}'


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    output: str
    output_truncated: bool
    timed_out: bool


@dataclass(frozen=True)
class DirectoryResult:
    path: str
    restart_required: bool


@dataclass(frozen=True)
class RequestFailure:
    message: str


RequestArguments = Union[CommandArguments, DirectoryArguments]
RequestResult = Union[CommandResult, DirectoryResult, RequestFailure]


@dataclass
class HostRequest:
    """The queue owns the status and result. Reviewers receive a snapshot."""

    arguments: RequestArguments
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: float = field(default_factory=time.time)
    status: RequestStatus = RequestStatus.PENDING
    result: Optional[RequestResult] = None

    @property
    def kind(self) -> RequestKind:
        return RequestKind.COMMAND if isinstance(self.arguments, CommandArguments) else RequestKind.DIRECTORY

    def to_wire(self) -> dict:
        record = asdict(self)
        record['kind'] = self.kind
        if self.result is None:
            del record['result']
        return record

    @classmethod
    def from_pending(cls, record: dict) -> 'HostRequest':
        """Read a validated pending request from the host-only approval socket."""
        fields = record['arguments'].copy()
        arguments: RequestArguments
        if RequestKind(record['kind']) == RequestKind.COMMAND:
            fields['argv'] = tuple(fields['argv'])
            arguments = CommandArguments(**fields)
        else:
            fields['scope'] = GrantScope(fields['scope'])
            arguments = DirectoryArguments(**fields)
        return cls(arguments, request_id=record['request_id'], created_at=record['created_at'])
