"""Create default guest instructions without replacing existing user files."""
from pathlib import Path
import sys

work = Path('/agent-data/work')
try:
    with (work / 'AGENT.md').open('x') as file:
        file.write(sys.stdin.read())
except FileExistsError:
    pass
for name in ('AGENTS.md', 'CLAUDE.md'):
    try:
        (work / name).symlink_to('AGENT.md')
    except FileExistsError:
        pass
