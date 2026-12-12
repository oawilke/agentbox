"""Create project-local state without replacing existing files."""
import os
from pathlib import Path

from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE


def prepare_project_state(control_directory: Path) -> Path:
    root = control_directory / '.agentbox'
    if root.is_symlink():
        raise ValueError('The project’s .agentbox directory must not be a symlink.')
    root.mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
    ensure_state_gitignore(root)
    return root


def ensure_state_gitignore(root: Path) -> None:
    """Keep agent data out of Git while preserving existing user rules."""
    try:
        descriptor = os.open(root / '.gitignore', os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        return
    with os.fdopen(descriptor, 'w') as file:
        file.write('*\n!.gitignore\n!config.json\n')
