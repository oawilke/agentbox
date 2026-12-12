"""Docker commands and the checks required before changing a workspace mount."""
import csv
import io
import os
from pathlib import Path
import re
import subprocess

from .paths import find_executable


WORKSPACE_LABEL = 'io.agentbox.workspace'


def run_docker(*arguments: str, capture=False, check=True, **options) -> subprocess.CompletedProcess:
    return subprocess.run(
        [find_executable('docker'), *arguments], cwd='/', text=True, check=check,
        stdout=subprocess.PIPE if capture else None, **options,
    )


def require_local_engine() -> None:
    # Docker gives an explicit context precedence over DOCKER_HOST.
    endpoint = None
    if not os.environ.get('DOCKER_CONTEXT'):
        endpoint = os.environ.get('DOCKER_HOST')
    if not endpoint:
        endpoint = run_docker(
            'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}', capture=True,
        ).stdout.strip()
    if not endpoint.startswith('unix://'):
        raise ValueError('Choose a local Docker Engine or Docker Desktop Unix-socket context.')


def workspace_containers(workspace_key: str, engine_record: Path) -> list[str]:
    if engine_record.is_symlink():
        raise ValueError('The Docker daemon record must not be a symlink.')
    require_local_engine()
    engine_id = run_docker('info', '--format', '{{.ID}}', capture=True).stdout.strip()
    if not engine_id:
        raise ValueError('Could not identify the local Docker daemon.')

    # Revoking on a different daemon would leave the original container running.
    if engine_record.exists() and engine_record.read_text() != engine_id:
        raise ValueError('Switch back to this project’s original Docker daemon before changing grants.')
    if not engine_record.exists():
        engine_record.write_text(engine_id)

    container_ids = run_docker(
        'ps', '-aq', '--filter', f'label={WORKSPACE_LABEL}={workspace_key}', capture=True,
    ).stdout.split()
    if any(not re.fullmatch(r'[0-9a-f]{12,64}', value) for value in container_ids):
        raise ValueError('Unexpected container ID from Docker.')
    return container_ids


def bind_mount(source: Path, target: str, readonly=False) -> str:
    """Quote for Docker's CSV parser, which is separate from shell quoting."""
    fields = ['type=bind', f'source={source}', f'target={target}', 'bind-recursive=disabled']
    if readonly:
        fields.append('readonly')
    return mount_options(fields)


def excluded_mount(target: str) -> str:
    """Cover a folder with an empty, read-only filesystem owned by root."""
    return mount_options(['type=tmpfs', f'target={target}', 'tmpfs-mode=0700', 'readonly'])


def mount_options(fields) -> str:
    """Serialize mount fields without losing commas inside paths."""
    output = io.StringIO()
    csv.writer(output, lineterminator='\n').writerow(fields)
    return output.getvalue().rstrip('\n')
