"""Unix permission values used for private Agentbox state."""
import os


# Unix modes use octal: owner permissions, group permissions, other permissions.
PRIVATE_DIRECTORY_MODE = 0o700  # Only the owner can list, enter, or change it.
PRIVATE_FILE_MODE = 0o600       # Only the owner can read or change it.


def open_lock_file(path):
    # Project-local state must not follow a lock-file symlink into another file.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, PRIVATE_FILE_MODE)
    return os.fdopen(descriptor, 'a')


def make_new_files_private() -> None:
    # A umask removes permissions from newly created files and directories.
    # Remove every group/other permission; leave the owner's permissions alone.
    block_group_and_other_access = 0o077
    os.umask(block_group_and_other_access)
