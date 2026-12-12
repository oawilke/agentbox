"""Build and cache the selected agent's image for the current host user."""
import hashlib
import os
import subprocess

from .agent import Agent
from .docker import run_docker
from .paths import APP_DIRECTORY


def image_sources():
    """Every guest source copied by Docker must participate in cache identity."""
    for filename in (
        'Dockerfile', '.dockerignore',
        'runtime/guest.mjs', 'runtime/start.mjs', 'runtime/control.mjs',
        'runtime/protocol.mjs', 'runtime/guest-relay.mjs', 'runtime/agent-config.mjs',
        'runtime/tool-config.mjs', 'runtime/json-settings.mjs',
        'runtime/tools/host-tools.mjs', 'runtime/tools/server-instructions.md',
        'runtime/tools/request-directory-access.md', 'runtime/tools/run-host-command.md',
    ):
        yield APP_DIRECTORY / filename


def build_image(agent: Agent, force=False) -> str:
    digest = hashlib.sha256()
    for source in image_sources():
        digest.update(source.relative_to(APP_DIRECTORY).as_posix().encode())
        digest.update(b'\0')
        digest.update(source.read_bytes())
        digest.update(b'\0')

    uid, gid = os.getuid(), os.getgid()
    if uid == 0:
        raise ValueError('Run agentbox as your normal user.')

    tag = f'agentbox-{agent.value}:{uid}-{gid}-{digest.hexdigest()[:12]}'
    if not force:
        result = run_docker('image', 'inspect', tag, capture=True, stderr=subprocess.DEVNULL, check=False)
        if result.returncode == 0:
            return tag

    refresh_flags = ['--pull', '--no-cache'] if force else []
    run_docker(
        'build', *refresh_flags, '--target', agent,
        '--build-arg', f'BOX_UID={uid}', '--build-arg', f'BOX_GID={gid}',
        '-t', tag, str(APP_DIRECTORY),
    )
    return tag
