"""Persistent project identity, folder grants, and exclusive workspace changes."""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
from typing import Optional

from .agent import Agent
from .auth import AuthMode
from .docker import run_docker, workspace_containers
from .host_bridge import APPROVAL_TIMEOUT_SECONDS, ask_host_server
from .paths import (
    blocking_exclusion,
    folders_overlap,
    matching_exclusions,
    path_is_within,
    private_host_paths,
    same_path,
    validate_folder,
    validate_link_name,
)
from .permissions import PRIVATE_DIRECTORY_MODE, PRIVATE_FILE_MODE, open_lock_file
from . import project_settings
from .project_state import prepare_project_state


@dataclass(frozen=True)
class Grant:
    name: str
    folder: Path
    writable: bool

    def listing(self) -> str:
        mode = 'rw' if self.writable else 'ro'
        return f'{mode}  /linked/{self.name}  {self.folder}'

    def covers(self, requested: 'Grant') -> bool:
        """An existing writable share also satisfies a read-only request."""
        if self.name != requested.name or self.folder != requested.folder:
            return False
        return self.writable or not requested.writable


class Workspace:
    def __init__(self):
        # This directory supplies host settings and identity; it is not mounted.
        self.control_directory = Path.cwd().resolve()

        # Keep this identity stable for Docker labels and saved agent profiles.
        identity = f'{os.getuid()}:{Path.home()}:{self.control_directory}'
        self.key = hashlib.sha256(identity.encode()).hexdigest()[:20]
        self.root = prepare_project_state(self.control_directory)

        configured_data = project_settings.agent_data_directory(self.control_directory)
        if configured_data is None:
            self.agent_data_base = self.root
            self.agent_data_root = self.root
        else:
            # Projects sharing a storage base still need separate homes.
            self.agent_data_base = configured_data
            self.agent_data_root = configured_data / self.key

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

    @contextmanager
    def launcher_lock(self):
        """Keep one launcher in charge, including during a grant-driven restart."""
        with open_lock_file(self.root / 'launcher.lock') as lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('A launcher is already active in this project. Exit it or use agentbox stop.')
            yield

    def active_containers(self) -> list[str]:
        return workspace_containers(self.key, self.root / 'engine')

    def grants(self) -> list[Grant]:
        grants = []
        occupied = [self.control_directory]

        for link in sorted(self.links.iterdir()):
            validate_link_name(link.name)
            if not link.is_symlink():
                raise ValueError(f'Expected a symlink at {link}')

            target = Path(os.readlink(link))
            resolved = target.resolve(strict=True)
            if target != resolved:
                raise ValueError(f'Link target has changed. Disallow and allow {link.name} again.')
            self.validate_grant_folder(resolved)

            if any(folders_overlap(resolved, folder) for folder in occupied):
                raise ValueError(f'Overlapping grant: {link}. Use distinct folders.')

            writable = (self.writable_markers / link.name).is_file()
            grants.append(Grant(link.name, resolved, writable))
            occupied.append(resolved)

        return grants

    def session_grants(self, timeout=5) -> list[Grant]:
        """Ask the active launcher for its temporary shares."""
        try:
            records = ask_host_server(self, {'operation': 'grants'}, timeout=timeout)
        except (FileNotFoundError, ConnectionRefusedError):
            return []

        return [
            Grant(item['name'], Path(item['folder']), item['writable'])
            for item in records
        ]

    def current_grants(self) -> list[Grant]:
        """A session grant may temporarily upgrade a saved share to writable."""
        grants = {grant.name: grant for grant in self.grants()}
        for grant in self.session_grants():
            grants[grant.name] = grant

        return list(grants.values())

    def excluded_folders(self, *, shared_folders=()) -> list[Path]:
        """Fail closed if a saved exclusion disappeared or became a symlink."""
        folders = project_settings.excluded_folders(self.control_directory, shared_folders=shared_folders)
        for folder in folders:
            if not folder.is_dir() or folder.resolve() != folder:
                raise ValueError(f'Excluded folder is missing or changed: {folder}. '
                                 'Restore it or remove its rule with agentbox allow PATH.')
        return folders

    def validate_grant_folder(self, folder: Path) -> Path:
        if blocking_exclusion(folder, self.excluded_folders()):
            raise ValueError(f'This folder is excluded from guest access: {folder}')
        return self._validate_share_target(folder)

    def _validate_share_target(self, folder: Path) -> Path:
        validate_folder(folder)
        if folders_overlap(folder, self.agent_data_base.resolve()):
            raise ValueError(
                'This grant would expose Agentbox agent data. '
                'Keep agent-data storage outside granted folders.'
            )
        return folder

    def validate_grant_change(self, requested: Grant, existing: list[Grant]) -> None:
        """Reject conflicting names, overlapping shares, and control-directory access."""
        # On case-insensitive volumes, "docs" may address the saved "Docs" link
        # and its write marker. Require the exact spelling before changing either.
        link = self.links / requested.name
        known_names = {grant.name for grant in existing}
        if link.is_symlink() and requested.name not in known_names:
            raise ValueError(f'Use the exact spelling of the existing share name: {requested.name}.')

        for grant in existing:
            if grant.name == requested.name and grant.folder != requested.folder:
                raise ValueError(f'{grant.name} already points to {grant.folder}. '
                                 'Disallow it before reusing the name.')
            if grant.name != requested.name and folders_overlap(grant.folder, requested.folder):
                raise ValueError(f'Already granted through {grant.name}.')

        if folders_overlap(self.control_directory, requested.folder):
            raise ValueError('This folder would expose Agentbox’s host-only control directory.')

    def agent_data(self, agent: Agent, authentication: AuthMode) -> Path:
        """Keep histories and settings separate for each agent and login mode."""
        directory_name = 'home-' + agent
        if authentication == AuthMode.CONTAINER:
            directory_name += '-container'

        directory = self.agent_data_root / directory_name
        self._validate_agent_home(directory)

        directory.mkdir(parents=True, mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)
        for folder in ('tmp', 'work'):
            (directory / folder).mkdir(mode=PRIVATE_DIRECTORY_MODE, exist_ok=True)

        return directory

    def _validate_agent_home(self, directory: Path) -> None:
        if directory.is_symlink():
            raise ValueError(f'Agentbox data must be a separate directory, not a symlink: {directory}')

        home = directory.resolve()
        if any(folders_overlap(home, folder) for folder in self.excluded_folders()):
            raise ValueError('Agentbox data must not overlap excluded folders.')
        if any(folders_overlap(home, path) for path in private_host_paths()):
            raise ValueError('Agentbox data must be separate from host credentials and agent directories.')

        # The default home lives inside the project, but it must never contain the project.
        for path in (self.control_directory, self.root):
            if path_is_within(path.resolve(), home):
                raise ValueError(
                    'Agentbox data must not expose the host control directory or private control state.'
                )

        for path in (self.links, self.writable_markers):
            if folders_overlap(home, path.resolve()):
                raise ValueError('Agentbox data must not overlap grant metadata.')

    def host_command_root(self) -> Path:
        return project_settings.host_command_root(self.control_directory)

    def set_host_command_root(self, directory: Path) -> None:
        project_settings.set_host_command_root(self.control_directory, directory)

    def allow(
        self,
        name: Optional[str],
        target: Path,
        writable: bool,
        announce=True,
        *,
        resume_session=False,
    ) -> None:
        """Unblock an exact exclusion, inherit a parent share, or save a new grant."""
        excluded = project_settings.excluded_folders(self.control_directory)
        matches = matching_exclusions(target, excluded)
        if matches:
            if name is not None or writable:
                raise ValueError('Remove an exclusion with agentbox allow PATH, without a name or --write.')
            remaining = [folder for folder in excluded if folder not in matches]
            self._remove_exclusion(matches[0], remaining, announce)
            return

        folder = self.validate_grant_folder(target.expanduser().resolve(strict=True))
        grant = self._plan_grant(folder, name, writable)
        if grant is None:
            return

        self.stop(quiet=not announce, end_launch=not resume_session)
        self._save_grant(grant)
        if announce:
            self._print_grant(grant)

    def _plan_grant(self, folder: Path, name: Optional[str], writable: bool) -> Optional[Grant]:
        """Resolve conflicts before stopping the container or changing permissions."""
        if name is None and self._inherits_shared_access(folder, writable):
            return None

        grant = Grant(validate_link_name(name or folder.name), folder, writable)
        saved = self.grants()
        if grant in saved:
            return None

        self.validate_grant_change(grant, saved)
        return grant

    def _remove_exclusion(self, folder: Path, remaining: list[Path], announce: bool) -> None:
        """A missing or replaced folder only needs its stale rule removed."""
        grant = None
        if folder.is_dir() and folder.resolve() == folder:
            parent = blocking_exclusion(folder, remaining)
            if parent:
                raise ValueError(f'A parent folder is excluded: {parent}. Allow that parent first.')

            self._validate_share_target(folder)
            grant = self._plan_grant(folder, name=None, writable=False)

        self.stop(quiet=not announce, end_launch=True)

        # If the parent was revoked, create the read-only share before lifting the block.
        if grant:
            self._save_grant(grant)
        try:
            project_settings.set_excluded_folders(self.control_directory, remaining)
        except (OSError, ValueError):
            if grant:
                (self.links / grant.name).unlink(missing_ok=True)
            raise

        if announce:
            print(f'Removed exclusion for {folder}')
            if grant:
                self._print_grant(grant)

    def _print_grant(self, grant: Grant) -> None:
        mode = 'read-write' if grant.writable else 'read-only'
        print(f'{self.links / grant.name} -> {grant.folder} ({mode})')

    def _save_grant(self, grant: Grant) -> None:
        link = self.links / grant.name
        marker = self.writable_markers / grant.name

        if not link.is_symlink():
            marker.unlink(missing_ok=True)
            link.symlink_to(grant.folder, target_is_directory=True)

        if grant.writable:
            marker.touch(mode=PRIVATE_FILE_MODE)
        else:
            marker.unlink(missing_ok=True)

    def disallow(self, name_or_folder: str) -> None:
        """Keep named-share removal; host paths add a folder exclusion."""
        is_name = '/' not in name_or_folder and name_or_folder not in ('.', '..')
        if is_name and (self.links / name_or_folder).is_symlink():
            self._revoke_share(name_or_folder)
            return

        grants = self.current_grants()
        for grant in grants:
            if grant.name == name_or_folder:
                self._revoke_share(grant.name, grant.folder)
                return

        path = Path(name_or_folder).expanduser()
        if is_name and not path.is_dir():
            raise ValueError(f'No grant named {name_or_folder}.')

        folder = path.resolve(strict=True)
        for grant in grants:
            if same_path(grant.folder, folder):
                self._revoke_share(grant.name, folder)
                return

        if not any(path_is_within(folder, grant.folder) for grant in grants):
            print(f'Folder is not shared: {folder}')
            return
        self.exclude(folder)

    def exclude(self, folder: Path) -> None:
        """Block a host subfolder in every grant, after stopping old mounts."""
        target = folder.expanduser().resolve(strict=True)
        if not target.is_dir():
            raise ValueError(f'Excluded path is not a folder: {target}')

        folders = self.excluded_folders()
        if any(same_path(target, saved) for saved in folders):
            return

        for grant in self.grants():
            if path_is_within(grant.folder, target):
                raise ValueError(f'To revoke the whole {grant.name} grant, use agentbox disallow {grant.name}.')

        self.stop(end_launch=True)
        project_settings.set_excluded_folders(self.control_directory, [*folders, target])
        print(f'Excluded {target}')

    def stop(self, quiet=False, *, end_launch=False, timeout=5) -> None:
        """Manual permission changes also cancel approvals and pending restarts."""
        if end_launch:
            try:
                ask_host_server(self, {'operation': 'stop'}, timeout=timeout)
            except (FileNotFoundError, ConnectionRefusedError):
                pass

        container_ids = self.active_containers()
        if container_ids:
            run_docker('rm', '-f', *container_ids, capture=quiet)

    def create_shortcut(self, path: Path) -> Path:
        alias = path.expanduser().absolute()
        if not (alias.is_symlink() and alias.resolve() == self.links):
            alias.symlink_to(self.links, target_is_directory=True)
        return alias

    def print_grants(self) -> None:
        temporary = self.session_grants(timeout=APPROVAL_TIMEOUT_SECONDS)
        overridden = {grant.name for grant in temporary}

        for grant in self.grants():
            if grant.name not in overridden:
                print(grant.listing())

        for folder in self.excluded_folders():
            print(f'no  {folder} (excluded)')

        for grant in temporary:
            print(f'{grant.listing()} (this launch)')

    def _inherits_shared_access(self, folder: Path, writable: bool) -> bool:
        """An already shared subfolder keeps its parent's access mode."""
        for grant in self.current_grants():
            if not path_is_within(folder, grant.folder) or same_path(folder, grant.folder):
                continue
            if writable and not grant.writable:
                raise ValueError(f'This subfolder inherits read-only access from {grant.name}. '
                                 'Change the parent share to grant write access.')
            return True
        return False

    def _revoke_share(self, name: str, folder: Optional[Path] = None) -> None:
        """Use the same shutdown order for saved and session-only shares."""
        name = validate_link_name(name)
        self.stop(end_launch=True)

        link = self.links / name
        if link.is_symlink():
            link.unlink()
            (self.writable_markers / name).unlink(missing_ok=True)
            print(f'Removed {link}')
        else:
            print(f'Removed session access to {folder}')
