"""Report whether the guest login callback is listening, without probe connections."""
from pathlib import Path
import sys
import time

port = int(sys.argv[1])

def login_is_listening():
    """Inspect kernel socket state without disturbing the callback server."""
    for table in ('/proc/net/tcp', '/proc/net/tcp6'):
        path = Path(table)
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            fields = line.split()
            local_port = int(fields[1].rsplit(':', 1)[1], 16)
            if fields[3] == '0A' and local_port == port:
                return True
    return False

print('ready', flush=True)
while True:
    print('listening' if login_is_listening() else 'idle', flush=True)
    time.sleep(0.25)
