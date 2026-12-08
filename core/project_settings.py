"""Project-local preferences. These settings never authorize host operations."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import uuid
from typing import Optional

from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE


@contextmanager
def settings_directory(project: Path, create=False):
    # Pin the directory so concurrent path changes cannot redirect config writes
    # into a different host folder. The guest never receives this directory.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    project_descriptor = os.open(project, directory_flags)
    settings_descriptor = None
    try:
        if create:
            try:
                os.mkdir('.agentbox', mode=PRIVATE_DIRECTORY_MODE, dir_fd=project_descriptor)
            except FileExistsError:
                pass
        settings_descriptor = os.open('.agentbox', directory_flags, dir_fd=project_descriptor)
        yield settings_descriptor
    finally:
        if settings_descriptor is not None:
            os.close(settings_descriptor)
        os.close(project_descriptor)


def read_settings(project: Path) -> dict:
    try:
        with settings_directory(project) as directory:
            descriptor = os.open('config.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            with os.fdopen(descriptor) as file:
                content = file.read(64 * 1024 + 1)
                if len(content) > 64 * 1024:
                    raise ValueError('.agentbox/config.json is too large.')
                settings = json.loads(content)
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError('.agentbox/config.json must contain a JSON object.')
    return settings


def host_command_root(project: Path) -> Path:
    value = read_settings(project).get('host_command_root', '.')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('host_command_root must be a directory path.')
    directory = Path(value).expanduser()
    if not directory.is_absolute():
        directory = project / directory
    directory = directory.resolve(strict=True)
    if not directory.is_dir():
        raise ValueError(f'Host command root is not a directory: {directory}')
    return directory


def agent_data_directory(project: Path) -> Optional[Path]:
    """Optional storage base. It may be created later when an agent needs it."""
    settings = read_settings(project)
    if 'agent_data_directory' not in settings:
        return None
    value = settings['agent_data_directory']
    if not isinstance(value, str) or not value.strip():
        raise ValueError('agent_data_directory must be a nonempty directory path.')
    directory = Path(value).expanduser()
    if not directory.is_absolute():
        directory = project / directory
    return directory.resolve()


def set_host_command_root(project: Path, directory: Path) -> None:
    target = directory.expanduser()
    if not target.is_absolute():
        target = project / target
    if not target.resolve(strict=True).is_dir():
        raise ValueError(f'Host command root is not a directory: {target}')
    settings = read_settings(project)
    settings['host_command_root'] = str(directory)
    with settings_directory(project, create=True) as descriptor:
        temporary = 'config-' + uuid.uuid4().hex + '.tmp'
        file_descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            PRIVATE_FILE_MODE, dir_fd=descriptor,
        )
        try:
            with os.fdopen(file_descriptor, 'w') as file:
                json.dump(settings, file, indent=2)
                file.write('\n')
            os.replace(temporary, 'config.json', src_dir_fd=descriptor, dst_dir_fd=descriptor)
        finally:
            try:
                os.unlink(temporary, dir_fd=descriptor)
            except FileNotFoundError:
                pass
