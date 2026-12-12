"""Select host credentials or an independent container login for one agent."""
from contextlib import contextmanager, nullcontext
from enum import Enum
import os
import subprocess

from .agent import Agent
from .login import forward_codex_logins
from .paths import APP_DIRECTORY, find_executable
from .processes import read_ready_line, stop_process


class AuthMode(str, Enum):
    HOST = 'host'
    CONTAINER = 'container'


class Provider(str, Enum):
    OPENAI = 'openai'
    OPENAI_CODEX = 'openai-codex'
    ANTHROPIC = 'anthropic'


class CredentialMode(str, Enum):
    OAUTH = 'oauth'
    KEY = 'key'
    NATIVE = 'native'


# Pi may try two providers, each with a 45-second authentication timeout.
RELAY_START_TIMEOUT_SECONDS = 105
MAX_READINESS_BYTES = 1024
RELAY_SHUTDOWN_TIMEOUT_SECONDS = 5


def read_relay_ready(
    process: subprocess.Popen,
    timeout=RELAY_START_TIMEOUT_SECONDS,
) -> tuple[Provider, CredentialMode]:
    """Read one bounded readiness line without hanging on partial output."""
    output = read_ready_line(
        process,
        timeout=timeout,
        maximum=MAX_READINESS_BYTES,
        description='host credential relay',
    )

    fields = output.decode('utf-8').split()
    if len(fields) != 2:
        raise ValueError('The host credential relay did not start.')

    provider, mode = fields
    if provider not in tuple(Provider) or mode not in (CredentialMode.OAUTH, CredentialMode.KEY):
        raise ValueError('The host credential relay did not start.')

    return Provider(provider), CredentialMode(mode)


@contextmanager
def credential_relay(node: str, agent: Agent, container_id: str, environment):
    process = subprocess.Popen(
        [node, str(APP_DIRECTORY / 'runtime' / 'host.mjs'), agent, container_id],
        cwd='/', env=environment, stdout=subprocess.PIPE,
    )
    try:
        yield read_relay_ready(process)
    finally:
        stop_process(process, RELAY_SHUTDOWN_TIMEOUT_SECONDS)
        process.stdout.close()


def host_relay_environment(agent: Agent) -> dict[str, str]:
    environment = dict(os.environ, AGENTBOX_DOCKER=find_executable('docker'))
    if agent != Agent.CLAUDE:
        environment['AGENTBOX_HOST_PI'] = find_executable('pi')
    return environment


@contextmanager
def agent_authentication(container_id: str, agent: Agent, authentication: AuthMode):
    """Keep native login callbacks separate from the host credential relay."""
    if authentication == AuthMode.CONTAINER:
        callback = forward_codex_logins(container_id) if agent == Agent.CODEX else nullcontext()
        with callback:
            yield AuthMode.CONTAINER, CredentialMode.NATIVE
    else:
        node = find_executable('node')
        environment = host_relay_environment(agent)
        with credential_relay(node, agent, container_id, environment) as ready:
            yield ready
