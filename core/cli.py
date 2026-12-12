"""Command parsing and dispatch; agent arguments pass through unchanged."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys

from .agent import Agent
from .approvals import ApprovalMode, review_requests
from .auth import AuthMode
from .docker import require_local_engine
from .host_bridge import APPROVAL_TIMEOUT_SECONDS
from .images import build_image
from .launch import launch
from .permissions import make_new_files_private
from .popup import review_popup
from .tmux import start_session
from .workspace import Workspace


def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Run Pi, Codex or Claude Code in a local Docker container.',
        allow_abbrev=False,
    )
    parser.add_argument(
        '--auth',
        type=AuthMode,
        choices=[mode.value for mode in AuthMode],
        default=AuthMode.HOST,
        help='Use host login (default) or an independent container login. Put before the command.',
    )
    parser.add_argument(
        '--approvals',
        type=ApprovalMode,
        choices=[mode.value for mode in ApprovalMode],
        default=ApprovalMode.TERMINAL,
        help='Approval UI: host terminal (default), tmux popups, or desktop system dialogs.',
    )

    commands = parser.add_subparsers(dest='command')
    parser.set_defaults(launch_agent=None)
    for agent in Agent:
        commands.add_parser(
            agent.value, help=f'Start {agent.value}; following arguments go to the agent.',
            add_help=False, allow_abbrev=False,
        ).set_defaults(launch_agent=agent)

    allow = commands.add_parser('allow', help='Share a host folder or remove its subfolder exclusion.')
    allow.add_argument('folder', type=Path)
    allow.add_argument('name', nargs='?')
    allow.add_argument('--write', action='store_true')

    disallow = commands.add_parser(
        'disallow',
        help='Revoke a named share or block a host subfolder; stops the active container.',
    )
    disallow.add_argument(
        'name_or_folder',
        help='Share name or host folder path (relative to this directory or absolute).',
    )

    links = commands.add_parser('links', help='Print the host links directory or give it a convenient name.')
    links.add_argument('--at', type=Path, metavar='PATH', help='Create a host shortcut at an unused path.')

    commands.add_parser('list', help='Show the approved folders.')
    commands.add_parser('stop', help='Stop this project’s container.')

    agent_names = [agent.value for agent in Agent]
    update = commands.add_parser('update', help='Rebuild an agent image.')
    update.add_argument('agent', type=Agent, choices=agent_names)

    data = commands.add_parser('data', help='Print the persistent data directory for an agent in this project.')
    data.add_argument('agent', nargs='?', type=Agent, choices=agent_names, default=Agent.PI)

    approvals = commands.add_parser('approvals', help='Review agent requests in a separate HOST terminal.')
    approval_modes = approvals.add_mutually_exclusive_group()
    approval_modes.add_argument('--watch', action='store_true', help='Wait for requests until interrupted.')
    approval_modes.add_argument('--popup', metavar='REQUEST_ID', help=argparse.SUPPRESS)

    host_root = commands.add_parser('host-root', help='Print or configure the default host-command directory.')
    host_root.add_argument('directory', nargs='?', type=Path)

    return parser


def main(arguments=None):
    make_new_files_private()
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    parser = command_parser()
    options, agent_arguments = parser.parse_known_args(arguments)

    # Agent subparsers deliberately accept no options. Everything after their
    # name, including --help and --auth, belongs to the agent itself.
    if agent_arguments and options.launch_agent is None:
        parser.error('unrecognized arguments: ' + ' '.join(agent_arguments))

    if options.launch_agent is not None or options.command is None:
        if options.approvals == ApprovalMode.POPUP and not os.environ.get('TMUX'):
            return start_session(arguments)
        return launch(
            Workspace(),
            options.launch_agent or Agent.PI,
            agent_arguments,
            authentication=options.auth,
            approval_ui=options.approvals,
        )

    if options.command == 'update':
        require_local_engine()
        build_image(options.agent, force=True)
        return 0

    workspace = Workspace()
    if options.command == 'approvals':
        if options.popup:
            review_popup(workspace, options.popup)
        else:
            review_requests(workspace, watch=options.watch)
        return 0

    with workspace.lock():
        run_workspace_command(workspace, options)
    return 0


def run_workspace_command(workspace: Workspace, options: argparse.Namespace) -> None:
    """Run a project command under the workspace lock."""
    command = options.command

    if command == 'allow':
        workspace.allow(name=options.name, target=options.folder, writable=options.write)
    elif command == 'disallow':
        workspace.disallow(options.name_or_folder)
    elif command == 'links':
        path = workspace.create_shortcut(options.at) if options.at else workspace.links
        print(path)
    elif command == 'stop':
        workspace.stop(end_launch=True, timeout=APPROVAL_TIMEOUT_SECONDS)
    elif command == 'list':
        workspace.print_grants()
    elif command == 'data':
        print(workspace.agent_data(options.agent, options.auth))
    elif command == 'host-root':
        if options.directory:
            workspace.set_host_command_root(options.directory)
        print(workspace.host_command_root())


def exit_on_termination(*_):
    raise SystemExit(143)


def run() -> None:
    signal.signal(signal.SIGTERM, exit_on_termination)
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'agentbox: {error}')
    except KeyboardInterrupt:
        sys.exit(130)
