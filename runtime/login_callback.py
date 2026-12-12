"""Fetch one guest OAuth callback over stdio; never forward host browser headers."""
import http.client
import json
import sys

connection = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]), timeout=110)
try:
    connection.request('GET', sys.stdin.buffer.read(8192).decode('ascii'),
                       headers={'Connection': 'close'})
    response = connection.getresponse()
    body = response.read(2 * 1024 * 1024 + 1)
    if len(body) > 2 * 1024 * 1024:
        raise ValueError('Login response too large')
    metadata = json.dumps([response.status, response.getheaders()]).encode('ascii')
    sys.stdout.buffer.write(metadata + b'\n' + body)
finally:
    connection.close()
