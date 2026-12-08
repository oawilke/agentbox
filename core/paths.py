"""Locations and validation shared by workspace grants and container launches."""
import os
from pathlib import Path
import re
import shutil


APP_DIRECTORY = Path(__file__).resolve().parents[1]
AGENTS = ('pi', 'codex', 'claude')
AUTHENTICATION_MODES = ('host', 'container')


def legacy_state_directory() -> Path:
    return Path.home() / '.local' / 'share' / 'agentbox'


def host_approval_directory() -> Path:
    # Unix socket paths have a short OS limit. Keep this outside long project
    # and user-home paths, in an owner-only directory that may never be granted.
    return Path('/tmp').resolve() / f'agentbox-approvals-{os.getuid()}'


def find_executable(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        raise ValueError(f'{name} is required on the host.')
    return str(Path(executable).resolve())


def path_is_within(path: Path, directory: Path) -> bool:
    """Include the directory itself, accounting for filesystem case aliases."""
    if path == directory or directory in path.parents:
        return True
    # On a case-insensitive filesystem, different spellings can name the same
    # directory. Compare existing ancestors by identity as well as by spelling.
    for ancestor in (path, *path.parents):
        try:
            if directory.samefile(ancestor):
                return True
        except OSError:
            pass
    return False


def folders_overlap(first: Path, second: Path) -> bool:
    return path_is_within(first, second) or path_is_within(second, first)


def private_host_paths() -> list[Path]:
    """Host agent data and other private paths that must never be mounted."""
    home = Path.home().resolve()
    paths = [
        host_approval_directory(),
        home / '.pi', home / '.codex', home / '.claude', home / '.docker',
        home / '.claude.json', home / '.ssh', home / '.aws', Path('/var/run'),
        Path('/proc'), Path('/sys'), Path('/dev'),
    ]
    for variable in (
        'PI_CODING_AGENT_DIR', 'PI_CODING_AGENT_SESSION_DIR',
        'CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'DOCKER_CONFIG',
    ):
        if os.environ.get(variable):
            paths.append(Path(os.environ[variable]).expanduser())
    # Resolve protected paths too: ~/.codex may itself be a symlink elsewhere.
    return [path.resolve() for path in paths]


def validate_folder(folder: Path) -> Path:
    """Reject grants that expose host credentials or Agentbox's own control files.

    Callers resolve paths first, so symlinks cannot bypass these comparisons.
    Parents are forbidden too: mounting a parent exposes everything below it.
    """
    home = Path.home().resolve()
    forbidden = [legacy_state_directory().resolve(), APP_DIRECTORY, *private_host_paths()]

    if folder == home or folder in home.parents or any(folders_overlap(folder, path) for path in forbidden):
        raise ValueError(
            'Choose a project or reference folder outside credentials, control files '
            f'and system paths: {folder}'
        )
    if not folder.is_dir():
        raise ValueError(f'Folder does not exist: {folder}')
    return folder


def validate_link_name(name: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', name):
        raise ValueError(
            'Use a link name starting with a letter or digit, then letters, digits, '
            'dots, dashes or underscores.'
        )
    return name
