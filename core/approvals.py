"""Human approval UI, run in a separate host terminal from the agent's TUI."""
import json
import sys
import time

from .host_bridge import ask_host_server


def display_request(request):
    # JSON quoting makes control characters and embedded newlines visible,
    # rather than letting an untrusted request redraw or spoof the terminal.
    arguments = request['arguments']
    print(f'\nRequest {request["request_id"]}')
    print('Reason:', json.dumps(arguments['reason']))
    if request['kind'] == 'command':
        print('Run on HOST as your user, outside Docker. Approval applies once.')
        print('Working directory:', json.dumps(arguments['cwd']))
        print('Exact argument array:', json.dumps(arguments['argv']))
        print('Timeout:', arguments['timeout_seconds'], 'seconds')
    else:
        print('Directory:', json.dumps(arguments['path']))
        print('Guest path:', json.dumps('/linked/' + arguments['name']))
        print('Access:', 'read-write' if arguments['writable'] else 'read-only')
        print('Lifetime:', 'this launcher session' if arguments['scope'] == 'session' else 'permanent')
        print('Approval restarts Docker and resumes the saved agent session.')


def review_requests(workspace, watch=False):
    if not sys.stdin.isatty():
        raise ValueError('Review approvals interactively in a HOST terminal. Piped approvals are not accepted.')
    print('Agentbox host approvals. Nothing runs without a fresh approval. Ctrl-C to leave.')
    reviewed = False
    while True:
        try:
            pending = ask_host_server(workspace, {'operation': 'pending'})
        except (FileNotFoundError, ConnectionRefusedError):
            if not watch:
                print('No active launcher in this project.')
                return
            time.sleep(0.5)
            continue
        for request in pending:
            display_request(request)
            approved = input('Approve this request? [y/N] ').strip().lower() == 'y'
            result = ask_host_server(workspace, {
                'operation': 'decide', 'request_id': request['request_id'], 'approved': approved,
            })
            print('Request', result['status'] + '.')
            reviewed = True
        if not pending:
            if not watch:
                if not reviewed:
                    print('No pending requests. Use --watch to keep reviewing.')
                return
            time.sleep(0.5)
