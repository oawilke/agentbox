"""Launch, resume and clean up an agent container."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
from typing import Union

from .agent import Agent, resume_arguments
from .approvals import ApprovalMode
from .auth import AuthMode, CredentialMode, Provider, agent_authentication, host_relay_environment
from .docker import WORKSPACE_LABEL, require_local_engine, run_docker
from .host_bridge import guest_control, host_approval_server
from .host_requests import HostRequests
from .images import build_image
from .instructions import create_guest_instructions
from .mounts import container_mounts
from .paths import find_executable, folders_overlap
from .popup import ApprovalPopups
from .system_dialog import SystemApprovals
from .workspace import Workspace


def protect_host_executables(executables, writable_folders) -> None:
    """The guest must not modify programs that Agentbox later runs on the host."""
    for executable in executables:
        if not executable:
            continue
        executable_path = Path(executable).resolve()
        if any(folders_overlap(folder, executable_path) for folder in writable_folders):
            raise ValueError(f'A writable folder contains a host executable used by agentbox: {executable}')


def remove_container(container_id: str) -> None:
    result = run_docker('rm', '-f', container_id, capture=True, stderr=subprocess.PIPE, check=False)
    if result.returncode and 'No such container' not in result.stderr:
        print('Container cleanup failed. Run agentbox stop from this project.', file=sys.stderr)


def run_guest_agent(
    container_id: str,
    agent: Agent,
    arguments: list[str],
    provider: Union[Provider, AuthMode],
    mode: CredentialMode,
) -> int:
    terminal_flags = '-it' if sys.stdin.isatty() and sys.stdout.isatty() else '-i'
    result = run_docker(
        'exec', '--env', 'AGENTBOX_HOST_TOOLS=1', terminal_flags, container_id,
        'node', '/opt/agentbox/runtime/start.mjs', agent, provider, mode, *arguments,
        check=False,
    )
    return result.returncode


def start_container(workspace, requests, image, data_directory, host_executables) -> str:
    """Create the container with the current grants while holding the workspace lock."""
    grants = requests.all_grants()
    writable = [grant.folder for grant in grants if grant.writable]
    protect_host_executables(host_executables, [data_directory, *writable])

    shared = [grant.folder for grant in grants]
    exclusions = workspace.excluded_folders(shared_folders=shared)
    mounts = container_mounts(data_directory, grants, exclusions)

    result = run_docker(
        'run', '--detach', '--rm', '--init',
        '--cap-drop=ALL', '--security-opt=no-new-privileges',
        '--label', f'{WORKSPACE_LABEL}={workspace.key}',
        *mounts, image, 'sleep', 'infinity',
        capture=True,
    )
    return result.stdout.strip()


def run_container(
    workspace, agent, arguments, authentication, image, host_executables, requests,
    resume_message=None,
):
    """Run one agent session, releasing the workspace lock before interacting."""
    container_id = None
    try:
        with workspace.lock():
            if requests.stopping:
                return 0
            if workspace.active_containers():
                raise ValueError('A container is already active in this project. Exit it or use agentbox stop.')

            data_directory = workspace.agent_data(agent, authentication)
            container_id = start_container(workspace, requests, image, data_directory, host_executables)
            requests.acknowledge_mounted_grants()

        if resume_message is not None:
            arguments = resume_arguments(agent, arguments, resume_message, container_id=container_id)
        create_guest_instructions(container_id)

        auth = agent_authentication(container_id, agent, authentication)
        with guest_control(container_id, requests), auth as (provider, mode):
            return run_guest_agent(container_id, agent, arguments, provider, mode)
    finally:
        if container_id:
            remove_container(container_id)


def launch(
    workspace: Workspace,
    agent: Agent,
    arguments: list[str],
    authentication: AuthMode = AuthMode.HOST,
    approval_ui: ApprovalMode = ApprovalMode.TERMINAL,
) -> int:
    workspace.host_command_root()  # Validate project-local preferences before startup.
    host_executables = [sys.executable, find_executable('docker')]

    approval_display = None
    if approval_ui == ApprovalMode.POPUP:
        approval_display = ApprovalPopups()
        host_executables.append(approval_display.tmux)
    elif approval_ui == ApprovalMode.SYSTEM:
        approval_display = SystemApprovals()
        host_executables.append(approval_display.executable)

    if authentication == AuthMode.HOST:
        host_executables.append(find_executable('node'))
        environment = host_relay_environment(agent)
        host_executables.append(environment.get('AGENTBOX_HOST_PI'))

    require_local_engine()

    with workspace.launcher_lock(), ExitStack() as services:
        image = build_image(agent)
        requests = HostRequests(workspace)
        services.enter_context(host_approval_server(requests))
        if approval_display:
            services.enter_context(approval_display.watch(requests))

        resume_message = None
        while True:
            exit_code = run_container(
                workspace, agent, arguments, authentication,
                image, host_executables, requests, resume_message,
            )

            resume_message = requests.take_restart()
            if resume_message is None:
                return exit_code

            print(
                'Agentbox: directory access approved; restarting and resuming the saved session.',
                file=sys.stderr,
            )
