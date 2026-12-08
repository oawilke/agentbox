"""Command parsing and dispatch; agent arguments pass through unchanged."""
import argparse
from pathlib import Path
import signal
import subprocess
import sys

from .docker import require_local_engine
from .images import build_image
from .launch import launch
from .paths import AGENTS, AUTHENTICATION_MODES
from .permissions import make_new_files_private
from .workspace import Workspace
from .approvals import review_requests
from .host_bridge import ask_host_server


def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Run Pi, Codex or Claude Code in a local Docker container.',
        allow_abbrev=False,
    )
    parser.add_argument(
        '--auth', choices=AUTHENTICATION_MODES, default='host',
        help='Use host login (default) or an independent container login. Put before the command.',
    )
    commands = parser.add_subparsers(dest='command')
    for agent in AGENTS:
        commands.add_parser(
            agent, help=f'Start {agent}; following arguments go to the agent.',
            add_help=False, allow_abbrev=False,
        )

    allow = commands.add_parser('allow', help='Add a host folder for this project.')
    allow.add_argument('folder', type=Path)
    allow.add_argument('name', nargs='?')
    allow.add_argument('--write', action='store_true')

    disallow = commands.add_parser('disallow', help='Revoke a folder and end this project’s active container.')
    disallow.add_argument('name')

    links = commands.add_parser('links', help='Print the host links directory or give it a convenient name.')
    links.add_argument('--at', type=Path, metavar='PATH', help='Create a host shortcut at an unused path.')
    commands.add_parser('list', help='Show the approved folders.')
    commands.add_parser('stop', help='Stop this project’s container.')
    commands.add_parser('update', help='Rebuild an agent image.').add_argument('agent', choices=AGENTS)
    data = commands.add_parser('data', help='Print the persistent data directory for an agent in this project.')
    data.add_argument('agent', nargs='?', choices=AGENTS, default='pi')
    approvals = commands.add_parser('approvals', help='Review agent requests in a separate HOST terminal.')
    approvals.add_argument('--watch', action='store_true', help='Wait for requests until interrupted.')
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
    if options.command in AGENTS:
        return launch(Workspace(), options.command, agent_arguments, authentication=options.auth)
    if agent_arguments:
        parser.error('unrecognized arguments: ' + ' '.join(agent_arguments))
    if options.command is None:
        return launch(Workspace(), 'pi', [], authentication=options.auth)
    if options.command == 'update':
        require_local_engine()
        build_image(options.agent, force=True)
        return 0

    workspace = Workspace(stop_legacy_container=options.command == 'stop')
    if options.command == 'approvals':
        review_requests(workspace, watch=options.watch)
        return 0
    with workspace.lock():
        if options.command == 'allow':
            workspace.allow(name=options.name, target=options.folder, writable=options.write)
        elif options.command == 'disallow':
            workspace.disallow(options.name)
        elif options.command == 'links':
            path = workspace.create_shortcut(options.at) if options.at else workspace.links
            print(path)
        elif options.command == 'stop':
            try:
                ask_host_server(workspace, {'operation': 'stop'})
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            workspace.stop()
        elif options.command == 'list':
            try:
                temporary = ask_host_server(workspace, {'operation': 'grants'})
            except (FileNotFoundError, ConnectionRefusedError):
                temporary = []
            workspace.print_grants(exclude_names={grant['name'] for grant in temporary})
            for grant in temporary:
                mode = 'rw' if grant['writable'] else 'ro'
                print(f'{mode}  /linked/{grant["name"]}  {grant["folder"]} (this launch)')
        elif options.command == 'data':
            print(workspace.agent_data(options.agent, options.auth))
        elif options.command == 'host-root':
            if options.directory:
                workspace.set_host_command_root(options.directory)
            print(workspace.host_command_root())
    return 0


def exit_on_termination(*_):
    raise SystemExit(143)


def run() -> None:
    signal.signal(signal.SIGTERM, exit_on_termination)
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'agentbox: {error}')
    except KeyboardInterrupt:
        sys.exit(130)
