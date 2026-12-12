"""Default workspace guidance, created inside the guest without replacing user files."""
import subprocess

from .docker import run_docker
from .paths import APP_DIRECTORY


DEFAULT_INSTRUCTIONS = (APP_DIRECTORY / 'runtime' / 'AGENT.md').read_text()
GUEST_WRITE = (APP_DIRECTORY / 'runtime' / 'workspace_instructions.py').read_text()


def create_guest_instructions(container_id: str) -> None:
    """Create defaults as the guest user, leaving existing homes and files alone."""
    run_docker('exec', '-i', container_id, 'python3', '-I', '-c', GUEST_WRITE,
               input=DEFAULT_INSTRUCTIONS, capture=True, stderr=subprocess.PIPE, timeout=15)
