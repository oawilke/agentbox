// Guest HTTP requests travel over HTTP/2 streams on Docker exec stdio.
import http from 'node:http';
import { REQUEST_HEADERS, RESPONSE_HEADERS, selectHeaders } from './protocol.mjs';

/** Carry one guest POST through the relay and stream its response back. */
function forwardGuestRequest(relay, request, response) {
  if (request.method !== 'POST') {
    response.writeHead(405).end();
    return;
  }

  const headers = {
    ':method': 'POST',
    ':path': request.url,
    ...selectHeaders(request.headers, ['content-type', ...REQUEST_HEADERS]),
  };

  let stream;
  try {
    stream = relay.request(headers);
  } catch {
    response.writeHead(502).end();
    return;
  }

  stream.on('response', responseHeaders => {
    response.writeHead(
      responseHeaders[':status'],
      selectHeaders(responseHeaders, RESPONSE_HEADERS),
    );
    stream.pipe(response);
  });

  stream.on('error', () => {
    if (!response.headersSent) {
      response.writeHead(502);
    }
    response.end();
  });

  response.on('close', () => stream.close());
  request.on('error', () => stream.close());
  request.pipe(stream);
}

/** Create the guest's HTTP listener around its existing host relay connection. */
export function createGuestListener(relay) {
  return http.createServer((request, response) => {
    forwardGuestRequest(relay, request, response);
  });
}
