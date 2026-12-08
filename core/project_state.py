"""Project-local state creation and migration from the former global location."""
from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import shutil
import time

from .docker import run_docker, workspace_containers
from .host_bridge import ask_host_server_by_key
from .paths import legacy_state_directory, path_is_within
from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE, open_lock_file


LOCK_FILES = ('lock', 'launcher.lock')


def ensure_state_gitignore(root: Path) -> None:
    # Keep runtime state and native logins out of Git; preferences may be shared.
    # Preserve an existing ignore file rather than replacing the user's rules.
    try:
        descriptor = os.open(root / '.gitignore', os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        return
    with os.fdopen(descriptor, 'w') as file:
        file.write('*\n!.gitignore\n!config.json\n')


def migrate_legacy_state(legacy: Path, destination: Path, key: str, stop_active=False) -> None:
    if legacy.is_symlink():
        if legacy.resolve() == destination.resolve():
            return  # Compatibility pointer left by an earlier migration.
        raise ValueError(f'Legacy Agentbox state points elsewhere: {legacy}')
    if not legacy.exists():
        return
    if not legacy.is_dir() or path_is_within(destination.resolve(), legacy.resolve()):
        raise ValueError(f'Cannot move legacy Agentbox state from {legacy} into {destination}.')

    if stop_active:
        # `agentbox stop` must also work before the old state has been migrated.
        try:
            ask_host_server_by_key(key, {'operation': 'stop'})
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        if (legacy / 'engine').exists():
            containers = workspace_containers(key, legacy / 'engine')
            if containers:
                run_docker('rm', '-f', *containers, capture=True)

    deadline = time.monotonic() + 10
    with ExitStack() as locks:
        for name in LOCK_FILES:
            file = locks.enter_context(open_lock_file(legacy / name))
            while True:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not stop_active or time.monotonic() >= deadline:
                        raise ValueError('Exit the active Agentbox launcher before migrating its project state.')
                    # Let a stopped launcher finish cleanup and release its files.
                    time.sleep(0.1)
        if (legacy / 'engine').exists() and workspace_containers(key, legacy / 'engine'):
            raise ValueError('Stop the active project container before migrating its Agentbox state.')

        entries = [entry for entry in legacy.iterdir() if entry.name not in LOCK_FILES]
        for entry in entries:
            target = destination / entry.name
            if target.exists() or target.is_symlink():
                raise ValueError(f'Both old and local Agentbox state contain {entry.name}; reconcile them before migrating.')
        for entry in entries:
            shutil.move(str(entry), str(destination / entry.name))

        # Locks have no persistent contents; regenerate them at the new location.
        for name in LOCK_FILES:
            (legacy / name).unlink(missing_ok=True)
        legacy.rmdir()
        # Existing `agentbox links --at ...` shortcuts can still follow this.
        legacy.symlink_to(destination, target_is_directory=True)


def prepare_project_state(control_directory: Path, key: str, stop_active=False) -> Path:
    root = control_directory / '.agentbox'
    if root.is_symlink():
        raise ValueError('The project’s .agentbox directory must not be a symlink.')
    root.mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
    ensure_state_gitignore(root)
    with open_lock_file(root / 'migration.lock') as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another Agentbox process is preparing this project’s state.')
        migrate_legacy_state(legacy_state_directory() / key, root, key, stop_active=stop_active)
    return root
