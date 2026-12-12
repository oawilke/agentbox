"""Translate folder grants and exclusions into Docker mount arguments."""
from pathlib import Path

from .docker import bind_mount, excluded_mount
from .paths import path_is_within, relative_folder_path


def outer_exclusions(parent: Path, exclusions):
    """An excluded parent already covers all its excluded children."""
    covered = []
    for folder in sorted(exclusions, key=lambda path: len(path.parts)):
        if not path_is_within(folder, parent):
            continue
        if any(path_is_within(folder, ancestor) for ancestor in covered):
            continue

        covered.append(folder)
        yield relative_folder_path(folder, parent)


def ancestor_mounts(grant, guest_root, relative, anchored):
    """Pin writable ancestors once so they cannot be renamed around a block."""
    for ancestor in reversed(relative.parents):
        if ancestor == Path('.') or ancestor in anchored:
            continue

        source = grant.folder / ancestor
        destination = guest_root + '/' + ancestor.as_posix()
        yield bind_mount(source, destination)
        anchored.add(ancestor)


def grant_mounts(grant, exclusions):
    """Share a folder, pin exclusion ancestors, then cover the blocked paths."""
    guest_root = '/linked/' + grant.name
    yield bind_mount(grant.folder, guest_root, readonly=not grant.writable)

    anchored = set()
    for relative in outer_exclusions(grant.folder, exclusions):
        if grant.writable:
            yield from ancestor_mounts(grant, guest_root, relative, anchored)

        yield excluded_mount(guest_root + '/' + relative.as_posix())


def container_mounts(home, grants, exclusions) -> list[str]:
    """Format the validated home, shares, and exclusions as Docker arguments."""
    mounts = [bind_mount(home, '/agent-data')]
    for grant in grants:
        mounts.extend(grant_mounts(grant, exclusions))

    arguments = []
    for mount in mounts:
        arguments.extend(['--mount', mount])
    return arguments
