"""Launch one container, connect its credential relay, and clean up on exit."""
from contextlib import contextmanager
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from .docker import WORKSPACE_LABEL, bind_mount, require_local_engine, run_docker
from .images import build_image
from .host_bridge import guest_control, host_approval_server
from .host_requests import HostRequests
from .paths import APP_DIRECTORY, find_executable, folders_overlap
from .workspace import Workspace


# Pi may try two providers, each with a 45-second authentication timeout.
RELAY_START_TIMEOUT_SECONDS = 105
MAX_READINESS_BYTES = 1024
RELAY_SHUTDOWN_TIMEOUT_SECONDS = 5


def ensure_executables_outside_mounts(executables, folders) -> None:
    for executable in executables:
        if not executable:
            continue
        executable_path = Path(executable).resolve()
        if any(folders_overlap(folder, executable_path) for folder in folders):
            raise ValueError(f'A mounted folder contains a host executable used by agentbox: {executable}')


def container_mounts(workspace: Workspace, agent: str, authentication: str, grants) -> list[str]:
    data_directory = workspace.agent_data(agent, authentication)
    mounts = [
        '--mount', bind_mount(data_directory, '/agent-data'),
    ]
    for grant in grants:
        mount = bind_mount(grant.folder, '/linked/' + grant.name, readonly=not grant.writable)
        mounts.extend(['--mount', mount])
    return mounts


def read_relay_ready(process: subprocess.Popen, timeout=RELAY_START_TIMEOUT_SECONDS) -> list[str]:
    """Read one bounded readiness line without hanging on partial output."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    while b'\n' not in output:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
            raise ValueError('Timed out starting the host credential relay.')
        chunk = os.read(process.stdout.fileno(), MAX_READINESS_BYTES)
        if not chunk:
            raise ValueError('The host credential relay did not start.')
        output.extend(chunk)
        if len(output) > MAX_READINESS_BYTES:
            raise ValueError('The host credential relay returned an invalid readiness line.')

    ready = output.split(b'\n', 1)[0].decode('utf-8').split()
    if (len(ready) != 2 or ready[0] not in ('anthropic', 'openai', 'openai-codex')
            or ready[1] not in ('oauth', 'key')):
        raise ValueError('The host credential relay did not start.')
    return ready


@contextmanager
def credential_relay(node: str, agent: str, container_id: str, environment):
    process = subprocess.Popen(
        [node, str(APP_DIRECTORY / 'runtime' / 'host.mjs'), agent, container_id],
        cwd='/', env=environment, stdout=subprocess.PIPE,
    )
    try:
        yield read_relay_ready(process)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(RELAY_SHUTDOWN_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()


def remove_container(container_id: str) -> None:
    result = run_docker('rm', '-f', container_id, capture=True, stderr=subprocess.PIPE, check=False)
    if result.returncode and 'No such container' not in result.stderr:
        print('Container cleanup failed. Run agentbox stop from this project.', file=sys.stderr)


def run_guest_agent(container_id: str, agent: str, arguments: list[str], provider: str, mode: str) -> int:
    terminal_flags = '-it' if sys.stdin.isatty() and sys.stdout.isatty() else '-i'
    result = run_docker(
        'exec', '--env', 'AGENTBOX_HOST_TOOLS=1', terminal_flags, container_id, 'node', '/opt/agentbox/runtime/start.mjs',
        agent, provider, mode, *arguments, check=False,
    )
    return result.returncode


def host_relay_environment(agent: str) -> dict[str, str]:
    environment = dict(os.environ, AGENTBOX_DOCKER=find_executable('docker'))
    if agent != 'claude':
        environment['AGENTBOX_HOST_PI'] = find_executable('pi')
    return environment


def run_container(workspace, agent, arguments, authentication, image, host_executables, requests):
    container_id = None
    try:
        with workspace.lock():
            if requests.stopping:
                return 0
            if workspace.active_containers():
                raise ValueError('A container is already active in this project. Exit it or use agentbox stop.')
            grants = requests.all_grants()
            data_directory = workspace.agent_data(agent, authentication)
            ensure_executables_outside_mounts(
                host_executables,
                [data_directory, *(grant.folder for grant in grants)],
            )
            mounts = container_mounts(workspace, agent, authentication, grants)
            container_id = run_docker(
                'run', '--detach', '--rm', '--init', '--cap-drop=ALL',
                '--security-opt=no-new-privileges', '--label', f'{WORKSPACE_LABEL}={workspace.key}',
                *mounts, image, 'sleep', 'infinity', capture=True,
            ).stdout.strip()
            requests.acknowledge_mounted_grants()

        with guest_control(container_id, requests):
            if authentication == 'container':
                # Native model authentication does not involve the host relay.
                return run_guest_agent(container_id, agent, arguments, provider='container', mode='native')
            node = find_executable('node')
            environment = host_relay_environment(agent)
            with credential_relay(node, agent, container_id, environment) as ready:
                provider, mode = ready
                return run_guest_agent(container_id, agent, arguments, provider, mode)
    finally:
        if container_id:
            remove_container(container_id)


def resume_arguments(agent, initial_arguments, message):
    """Continue saved history without replaying the initial task as a new task."""
    if agent == 'codex':
        if initial_arguments and initial_arguments[0] == 'exec':
            return ['exec', 'resume', '--last', message]
        return ['resume', '--last', message]
    print_mode = ['-p'] if any(flag in initial_arguments for flag in ('-p', '--print')) else []
    return [*print_mode, '--continue', message]


def launch(workspace: Workspace, agent: str, arguments: list[str], authentication='host') -> int:
    workspace.host_command_root()  # Validate project-local preferences before startup.
    host_executables = [sys.executable, find_executable('docker')]
    if authentication == 'host':
        host_executables.append(find_executable('node'))
        environment = host_relay_environment(agent)
        host_executables.append(environment.get('AGENTBOX_HOST_PI'))
    require_local_engine()
    image = build_image(agent)
    with workspace.launcher_lock():
        requests = HostRequests(workspace)
        with host_approval_server(requests):
            current_arguments = arguments
            while True:
                exit_code = run_container(
                    workspace, agent, current_arguments, authentication, image, host_executables, requests,
                )
                message = requests.take_restart()
                if message is None:
                    return exit_code
                print('Agentbox: directory access approved; restarting and resuming the saved session.', file=sys.stderr)
                current_arguments = resume_arguments(agent, arguments, message)
