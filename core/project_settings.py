"""Project-local preferences. These settings never authorize host operations."""
import json
import os
from pathlib import Path
import tempfile
from typing import Optional

from .paths import path_is_within
from .permissions import PRIVATE_DIRECTORY_MODE


def settings_file(project: Path) -> Path:
    """Keep configuration in the project's real .agentbox directory."""
    filename = project / '.agentbox' / 'config.json'
    if filename.parent.is_symlink() or filename.is_symlink():
        raise ValueError('Agentbox settings must not be a symlink.')
    return filename


def read_settings(project: Path) -> dict:
    try:
        settings = json.loads(settings_file(project).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError('.agentbox/config.json must contain a JSON object.')

    return settings


def host_command_root(project: Path) -> Path:
    value = read_settings(project).get('host_command_root', '.')
    directory = directory_path(project, value, 'host_command_root').resolve(strict=True)
    if not directory.is_dir():
        raise ValueError(f'Host command root is not a directory: {directory}')
    return directory


def agent_data_directory(project: Path) -> Optional[Path]:
    """Optional storage base. It may be created later when an agent needs it."""
    settings = read_settings(project)
    if 'agent_data_directory' not in settings:
        return None
    return directory_path(project, settings['agent_data_directory'], 'agent_data_directory').resolve()


def set_host_command_root(project: Path, directory: Path) -> None:
    target = directory.expanduser()
    if not target.is_absolute():
        target = project / target
    if not target.resolve(strict=True).is_dir():
        raise ValueError(f'Host command root is not a directory: {target}')

    settings = read_settings(project)
    settings['host_command_root'] = str(directory)
    write_settings(project, settings)


def excluded_folders(project: Path, *, shared_folders=()) -> list[Path]:
    """Keep saved path spellings so a replaced symlink cannot move an exclusion."""
    values = read_settings(project).get('excluded_folders', [])
    if not isinstance(values, list):
        raise ValueError('excluded_folders must be a list of directory paths.')

    folders = []
    for value in values:
        folder = directory_path(project, value, 'excluded_folders entry')
        normalized = Path(os.path.abspath(folder))

        if folder.resolve() != normalized.resolve():
            raise ValueError('excluded_folders cannot combine symlinks with parent traversal. Use a canonical path.')

        # A relative rule can drift away from an absolute grant after a move.
        relative = not Path(value).expanduser().is_absolute()
        if relative and shared_folders and not any(
            path_is_within(normalized, share) for share in shared_folders
        ):
            raise ValueError(
                f'Relative exclusion {value} is outside every share. '
                'Set its intended absolute path in .agentbox/config.json.'
            )

        folders.append(normalized)
    return folders


def set_excluded_folders(project: Path, folders: list[Path]) -> None:
    """Keep exclusions tied to the same absolute host paths as saved shares."""
    settings = read_settings(project)
    settings['excluded_folders'] = [str(folder) for folder in sorted(set(folders))]
    write_settings(project, settings)


def write_settings(project: Path, settings: dict) -> None:
    """Write a private temporary file, then atomically replace the configuration."""
    filename = settings_file(project)
    filename.parent.mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            'w', dir=filename.parent, prefix='config-', suffix='.tmp', delete=False,
        ) as file:
            temporary = Path(file.name)
            json.dump(settings, file, indent=2)
            file.write('\n')

        temporary.replace(filename)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def directory_path(project: Path, value, setting: str) -> Path:
    """Interpret a path from user-edited JSON relative to the control directory."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{setting} must be a nonempty directory path.')
    directory = Path(value).expanduser()
    return directory if directory.is_absolute() else project / directory
