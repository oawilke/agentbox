// The host chooses the destination, method, and real credential for each request.
import http2 from 'node:http2';
import https from 'node:https';
import { Duplex } from 'node:stream';
import { destination, REQUEST_HEADERS, RESPONSE_HEADERS, selectHeaders } from './protocol.mjs';

const PROVIDER_IDLE_TIMEOUT_MS = 300_000;
const MAX_CONCURRENT_REQUESTS = 12;
const MAX_HEADER_BYTES = 16 * 1024;

/** Return a safe error without leaking provider bodies or credentials. */
function sendRelayError(stream, status, message) {
  if (stream.destroyed || stream.closed || stream.headersSent) {
    return;
  }
  stream.respond({ ':status': status, 'content-type': 'application/json' });
  stream.end(JSON.stringify({ error: { message } }));
}

/** Stream successful model responses and replace provider errors with safe text. */
function forwardProviderResponse(response, stream) {
  response.on('error', () => {
    if (!stream.destroyed && !stream.closed && !stream.writableEnded) {
      stream.close(http2.constants.NGHTTP2_INTERNAL_ERROR);
    }
  });
  if (stream.destroyed || stream.closed) {
    response.destroy();
    return;
  }

  const status = response.statusCode;
  if (status < 200 || status >= 300) {
    // Error bodies and redirects can echo a rejected key. Return a safe message.
    sendRelayError(
      stream, status >= 400 ? status : 502,
      `Provider returned HTTP ${status}. Check the model, host login and plan quota.`,
    );
    response.resume();
    return;
  }

  stream.respond({ ':status': status, ...selectHeaders(response.headers, RESPONSE_HEADERS) });
  response.pipe(stream);
}

/** Forward an allowed model request using host-selected headers and credentials. */
function forwardModelRequest(stream, headers, auth, send) {
  const url = destination(auth.provider, headers[':path']);
  if (!url || headers[':method'] !== 'POST') {
    sendRelayError(stream, 403, 'Route outside the model relay.');
    return;
  }

  // Content length, identity, cookies, destination, and auth are rebuilt here.
  const outboundHeaders = {
    'content-type': 'application/json',
    accept: 'text/event-stream, application/json',
    ...selectHeaders(headers, REQUEST_HEADERS),
  };
  try {
    Object.assign(outboundHeaders, auth.headers());

    const upstream = send(url, { method: 'POST', headers: outboundHeaders }, response => {
      forwardProviderResponse(response, stream);
    });

    upstream.on('error', () => sendRelayError(stream, 502, 'Provider connection failed.'));
    upstream.setTimeout(PROVIDER_IDLE_TIMEOUT_MS, () => upstream.destroy());
    stream.on('close', () => upstream.destroy());
    stream.pipe(upstream);
  } catch {
    sendRelayError(stream, 502, 'Host credential unavailable. Check your host login.');
  }
}

/** Handle the readiness handshake or dispatch one authenticated model request. */
function handleRelayStream(stream, headers, auth, onReady, send) {
  // Connection failures are handled per request without logging credentials.
  stream.on('error', () => {});
  if (headers[':method'] === 'GET' && headers[':path'] === '/ready') {
    stream.respond({ ':status': 204 });
    stream.end();
    onReady();
    return;
  }

  forwardModelRequest(stream, headers, auth, send);
}

/** Serve the model relay over Docker exec stdio without opening a host port. */
export function serve(child, auth, onReady, send = https.request) {
  const server = http2.createServer({
    settings: {
      maxConcurrentStreams: MAX_CONCURRENT_REQUESTS,
      maxHeaderListSize: MAX_HEADER_BYTES,
    },
  });
  server.on('sessionError', () => {});
  server.on('stream', (stream, headers) => {
    handleRelayStream(stream, headers, auth, onReady, send);
  });

  // Docker exec stdio is the only host/guest transport. No host port is opened.
  const transport = Duplex.from({ readable: child.stdout, writable: child.stdin });
  transport.on('error', () => {});
  server.emit('connection', transport);
  return server;
}
