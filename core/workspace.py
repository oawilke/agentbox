"""Persistent project identity, folder grants, and exclusive workspace changes."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
from typing import Optional

from .docker import run_docker, workspace_containers
from .paths import (
    AGENTS, AUTHENTICATION_MODES, folders_overlap, path_is_within, private_host_paths,
    validate_folder, validate_link_name,
)
from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE, open_lock_file
from . import project_settings
from .project_state import prepare_project_state


@dataclass(frozen=True)
class Grant:
    name: str
    folder: Path
    writable: bool


class Workspace:
    def __init__(self, stop_legacy_container=False):
        # This directory supplies host settings and identity; it is not mounted.
        self.control_directory = Path.cwd().resolve()
        # Keep this identity stable for Docker labels and legacy-state migration.
        identity = f'{os.getuid()}:{Path.home()}:{self.control_directory}'
        self.key = hashlib.sha256(identity.encode()).hexdigest()[:20]
        self.root = prepare_project_state(self.control_directory, self.key, stop_active=stop_legacy_container)
        configured_data = project_settings.agent_data_directory(self.control_directory)
        self.agent_data_base = configured_data if configured_data is not None else self.root
        # A shared custom storage base must still keep different projects apart.
        self.agent_data_root = configured_data / self.key if configured_data is not None else self.root
        self.links = self.root / 'links'
        self.writable_markers = self.root / 'writable'
        for folder in (self.links, self.writable_markers):
            if folder.is_symlink():
                raise ValueError(f'Agentbox control state must not be a symlink: {folder}')
            folder.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIRECTORY_MODE)

    @contextmanager
    def lock(self):
        """Serialize launches and grant changes for this project."""
        with open_lock_file(self.root / 'lock') as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            yield

    def grants(self) -> list[Grant]:
        grants = []
        for link in sorted(self.links.iterdir()):
            validate_link_name(link.name)
            if not link.is_symlink():
                raise ValueError(f'Expected a symlink at {link}')

            target = Path(os.readlink(link))
            resolved = target.resolve(strict=True)
            if target != resolved:
                raise ValueError(f'Link target has changed. Disallow and allow {link.name} again.')
            self.validate_grant_folder(resolved)
            other_folders = [self.control_directory] + [grant.folder for grant in grants]
            if any(folders_overlap(resolved, folder) for folder in other_folders):
                raise ValueError(f'Overlapping grant: {link}. Use distinct folders.')
            writable = (self.writable_markers / link.name).is_file()
            grants.append(Grant(link.name, resolved, writable))
        return grants

    def active_containers(self) -> list[str]:
        return workspace_containers(self.key, self.root / 'engine')

    def validate_grant_folder(self, folder: Path) -> Path:
        validate_folder(folder)
        if folders_overlap(folder, self.agent_data_base.resolve()):
            raise ValueError('This grant would expose Agentbox agent data. Keep agent-data storage outside granted folders.')
        return folder

    def agent_data(self, agent: str, authentication: str) -> Path:
        """Keep histories and settings separate for each agent and login mode."""
        if agent not in AGENTS or authentication not in AUTHENTICATION_MODES:
            raise ValueError('Unknown agent or authentication mode.')
        # Reuse existing homes in host mode. Container logins get a fresh home,
        # so relay settings and real credentials can never overwrite each other.
        directory_name = 'home-' + agent
        if authentication == 'container':
            directory_name += '-container'
        directory = self.agent_data_root / directory_name
        if directory.is_symlink():
            raise ValueError(f'Agentbox data must be a separate directory, not a symlink: {directory}')
        resolved_directory = directory.resolve()
        if any(folders_overlap(resolved_directory, path) for path in private_host_paths()):
            raise ValueError('Agentbox data must be separate from host credentials and agent directories.')
        if any(path_is_within(path.resolve(), resolved_directory) for path in (self.control_directory, self.root)):
            raise ValueError('Agentbox data must not expose the host control directory or private control state.')
        if any(folders_overlap(resolved_directory, path.resolve()) for path in (self.links, self.writable_markers)):
            raise ValueError('Agentbox data must not overlap grant metadata.')
        directory.mkdir(parents=True, mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
        for folder in ('tmp', 'work'):
            (directory / folder).mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
        return directory

    def stop(self, quiet=False) -> None:
        container_ids = self.active_containers()
        if container_ids:
            run_docker('rm', '-f', *container_ids, capture=quiet)

    @contextmanager
    def launcher_lock(self):
        """Keep one launcher in charge, including during a grant-driven restart."""
        with open_lock_file(self.root / 'launcher.lock') as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('A launcher is already active in this project. Exit it or use agentbox stop.')
            yield

    def host_command_root(self) -> Path:
        return project_settings.host_command_root(self.control_directory)

    def set_host_command_root(self, directory: Path) -> None:
        project_settings.set_host_command_root(self.control_directory, directory)

    def allow(self, name: Optional[str], target: Path, writable: bool, announce=True) -> None:
        target = self.validate_grant_folder(target.expanduser().resolve(strict=True))
        name = validate_link_name(name or target.name)
        for grant in self.grants():
            if grant.name == name:
                if grant.folder == target and grant.writable == writable:
                    return
                if grant.folder != target:
                    raise ValueError(f'{name} already points to {grant.folder}. Disallow it before reusing the name.')
            elif folders_overlap(grant.folder, target):
                raise ValueError(f'Already granted through {grant.name}.')
        if folders_overlap(self.control_directory, target):
            raise ValueError('This folder would expose Agentbox’s host-only control directory.')

        # Stop must succeed before changing access; otherwise old mounts survive.
        self.stop(quiet=not announce)
        link = self.links / name
        marker = self.writable_markers / name
        if not link.is_symlink():
            marker.unlink(missing_ok=True)
            link.symlink_to(target, target_is_directory=True)
        if writable:
            marker.touch(mode=PRIVATE_FILE_MODE)
        else:
            marker.unlink(missing_ok=True)
        mode = 'read-write' if writable else 'read-only'
        if announce:
            print(f'{link} -> {target} ({mode})')

    def disallow(self, name: str) -> None:
        link = self.links / validate_link_name(name)
        if not link.is_symlink():
            raise ValueError(f'No grant named {name}.')
        self.stop()
        link.unlink()
        (self.writable_markers / name).unlink(missing_ok=True)
        print(f'Removed {link}')

    def create_shortcut(self, path: Path) -> Path:
        alias = path.expanduser().absolute()
        if not (alias.is_symlink() and alias.resolve() == self.links):
            alias.symlink_to(self.links, target_is_directory=True)
        return alias

    def print_grants(self, exclude_names=()) -> None:
        for grant in self.grants():
            if grant.name in exclude_names:
                continue
            mode = 'rw' if grant.writable else 'ro'
            print(f'{mode}  /linked/{grant.name}  {grant.folder}')
