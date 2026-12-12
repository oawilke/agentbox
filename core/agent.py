"""Supported coding agents and the commands that resume their saved sessions."""
from enum import Enum
import re
import subprocess

from .docker import run_docker


class Agent(str, Enum):
    PI = 'pi'
    CODEX = 'codex'
    CLAUDE = 'claude'


def resume_arguments(
    agent: Agent,
    initial_arguments: list[str],
    message: str,
    *,
    container_id: str,
) -> list[str]:
    """Continue saved history without replaying the initial task as a new task."""
    if agent == Agent.CODEX:
        return _codex_resume_arguments(container_id, initial_arguments, message)

    print_mode = ['-p'] if '-p' in initial_arguments or '--print' in initial_arguments else []
    return [*print_mode, '--continue', message]


def _codex_options(container_id: str, *subcommands: str) -> dict[str, bool]:
    """Read option names and value placeholders from the guest's Codex CLI."""
    help_text = run_docker(
        'exec', container_id, 'codex', *subcommands, '--help',
        capture=True, stderr=subprocess.PIPE, timeout=15,
    ).stdout

    options = {}
    for line in help_text.splitlines():
        # Both "-m, --model <MODEL>" and "    --json" are valid declarations.
        match = re.match(r'^\s*(?:(-\w),\s+)?(--[\w-]+)(?:[ =](<[^>]+>))?', line)
        if not match:
            continue

        short, long, value = match.groups()
        options[long] = bool(value)
        if short:
            options[short] = bool(value)

    if not options:
        raise ValueError('Could not read Codex options from the container for session resume.')
    return options


def _codex_resume_arguments(container_id: str, arguments: list[str], message: str) -> list[str]:
    """Keep global and exec options in their original scopes, omitting task inputs."""
    command = []
    scope = ()
    before_command = True
    options = None

    tokens = iter(arguments)
    for token in tokens:
        if token == '--':
            break  # The remaining text is prompt data, even if it looks like flags.

        if not token.startswith('-') or token == '-':
            if before_command and token in ('exec', 'e'):
                command.append('exec')
                scope = ('exec',)
                options = None
            before_command = False
            continue

        if token == '--ephemeral':
            raise ValueError('Codex --ephemeral has no saved session to resume after a folder change.')

        if options is None:
            options = _codex_options(container_id, *scope)

        option = token.split('=', 1)[0] if token.startswith('--') else token[:2]
        if option not in options:
            continue  # Drop selectors specific to a previous resume, such as --last.

        value = None
        if options[option] and token == option:
            value = next(tokens, None)
            if value is None:
                raise ValueError(f'Missing value for Codex option {option}.')

        if option in ('-i', '--image', '--worktree', '--trust'):
            continue  # Do not resend attachments or repeat initial setup.

        command.append(token)
        if value is not None:
            command.append(value)

    return [*command, 'resume', '--last', message]
