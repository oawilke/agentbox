"""Locations and validation shared by workspace grants and container launches."""
import os
from pathlib import Path
import re
import shutil
from typing import Optional


APP_DIRECTORY = Path(__file__).resolve().parents[1]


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


def same_path(first: Path, second: Path) -> bool:
    """Compare saved paths even if missing, and existing paths by filesystem identity."""
    return first == second or (first.exists() and second.exists() and first.samefile(second))


def blocking_exclusion(folder: Path, excluded: list[Path]) -> Optional[Path]:
    """Find a saved rule that blocks the folder or one of its parents."""
    for rule in excluded:
        if path_is_within(folder, rule):
            return rule
    return None


def matching_exclusions(target: Path, excluded: list[Path]) -> list[Path]:
    """Prefer a saved path over any aliases of its replacement."""
    if not excluded:
        return []

    target = target.expanduser()
    spelling = Path(os.path.abspath(target))
    if spelling in excluded and spelling.resolve() != spelling:
        return [spelling]

    # Resolve ancestors first so "symlink/../folder" follows the filesystem.
    folder = target.parent.resolve() / target.name
    if folder in excluded:
        return [folder]

    # An alias may refer to a live rule, never to a redirected one.
    return [
        saved for saved in excluded
        if saved.resolve() == saved and same_path(saved, folder)
    ]


def relative_folder_path(folder: Path, parent: Path) -> Path:
    """Find a child's relative path even when the parent uses a case alias."""
    for ancestor in folder.parents:
        if same_path(ancestor, parent):
            return folder.relative_to(ancestor)
    raise ValueError(f'Folder is not below the shared parent: {folder}')


def private_host_paths() -> list[Path]:
    """Host agent data and other private paths that must never be mounted."""
    home = Path.home().resolve()
    paths = [
        host_approval_directory(),
        Path(os.environ.get('TMUX_TMPDIR', '/tmp')) / f'tmux-{os.getuid()}',
        home / '.pi', home / '.codex', home / '.claude', home / '.docker',
        home / '.claude.json', home / '.ssh', home / '.aws', Path('/var/run'),
        Path('/proc'), Path('/sys'), Path('/dev'),
    ]

    if os.environ.get('TMUX'):
        # Existing tmux sessions may use a custom socket outside the default directory.
        paths.append(Path(os.environ['TMUX'].rsplit(',', 2)[0]))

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
    forbidden = [APP_DIRECTORY, *private_host_paths()]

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
