"""Build and cache the selected agent's image for the current host user."""
import hashlib
import os
import subprocess

from .docker import run_docker
from .paths import APP_DIRECTORY


def image_sources():
    """Every guest source copied by Docker must participate in cache identity."""
    for filename in (
        'Dockerfile', '.dockerignore',
        'runtime/guest.mjs', 'runtime/start.mjs', 'runtime/control.mjs', 'runtime/host-tools.mjs',
        'runtime/protocol.mjs', 'runtime/guest-relay.mjs', 'runtime/agent-config.mjs',
        'runtime/tool-config.mjs', 'runtime/json-settings.mjs',
    ):
        yield APP_DIRECTORY / filename


def build_image(agent: str, force=False) -> str:
    digest = hashlib.sha256()
    for source in image_sources():
        digest.update(source.relative_to(APP_DIRECTORY).as_posix().encode())
        digest.update(b'\0')
        digest.update(source.read_bytes())
        digest.update(b'\0')

    uid, gid = os.getuid(), os.getgid()
    if uid == 0:
        raise ValueError('Run agentbox as your normal user.')
    tag = f'agentbox-{agent}:{uid}-{gid}-{digest.hexdigest()[:12]}'
    cached = False
    if not force:
        result = run_docker('image', 'inspect', tag, capture=True, stderr=subprocess.DEVNULL, check=False)
        cached = result.returncode == 0
    if not cached:
        refresh_flags = ['--pull', '--no-cache'] if force else []
        run_docker(
            'build', *refresh_flags, '--target', agent,
            '--build-arg', f'BOX_UID={uid}', '--build-arg', f'BOX_GID={gid}',
            '-t', tag, str(APP_DIRECTORY),
        )
    return tag
