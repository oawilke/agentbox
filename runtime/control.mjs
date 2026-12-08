// Guest gateway: requests travel over Docker exec; approval stays on the host.
import http from 'node:http';
import readline from 'node:readline';
import { HOST_TOOLS_PORT } from './protocol.mjs';

const MAX_BODY_BYTES = 64 * 1024;
const MAX_PENDING_REQUESTS = 16;
const ALLOWED_OPERATIONS = ['submit', 'status', 'wait'];
const pendingResponses = new Map();
let nextRequestId = 0;

/** Complete a gateway request with a JSON response. */
function reply(response, status, value) {
  response.writeHead(status, { 'content-type': 'application/json' });
  response.end(JSON.stringify(value));
}

/** Assign a transport ID and forward an allowed operation to the host. */
function forwardToHost(body, response) {
  try {
    const message = JSON.parse(body);
    if (!ALLOWED_OPERATIONS.includes(message.operation)) {
      throw new Error('Unsupported request.');
    }
    const id = ++nextRequestId;
    pendingResponses.set(id, response);
    response.on('close', () => pendingResponses.delete(id));
    // Assign the ID last so the caller cannot overwrite it.
    process.stdout.write(JSON.stringify({ ...message, id }) + '\n');
  } catch {
    reply(response, 400, {
      error: 'Only request submission and result retrieval are available.',
    });
  }
}

/** Read a bounded guest request and reject routes outside the host-tool API. */
function handleGuestRequest(request, response) {
  if (request.method !== 'POST' || request.url !== '/host-tools' || request.headers.origin) {
    reply(response, 403, { error: 'Unsupported host-tools route.' });
    return;
  }
  if (pendingResponses.size >= MAX_PENDING_REQUESTS) {
    reply(response, 429, { error: 'Too many host-tool requests.' });
    return;
  }

  const chunks = [];
  let bodySize = 0;
  request.on('data', chunk => {
    bodySize += chunk.length;
    if (bodySize > MAX_BODY_BYTES) {
      request.destroy();
    } else {
      chunks.push(chunk);
    }
  });
  request.on('error', () => response.destroy());
  request.on('end', () => {
    forwardToHost(Buffer.concat(chunks).toString('utf8'), response);
  });
}

/** Deliver one host result to the guest request waiting for its transport ID. */
function handleHostReply(line) {
  try {
    const message = JSON.parse(line);
    const response = pendingResponses.get(message.id);
    if (!response) {
      return;
    }
    pendingResponses.delete(message.id);
    if (message.error) {
      reply(response, 400, { error: message.error });
    } else {
      reply(response, 200, message.result);
    }
  } catch {
    process.exit(1);
  }
}

/** Start the loopback API and read replies from the dedicated host connection. */
function main() {
  const input = readline.createInterface({ input: process.stdin });
  input.on('line', handleHostReply);
  input.on('close', () => process.exit(0));

  const server = http.createServer(handleGuestRequest);
  server.on('error', () => process.exit(1));
  server.listen(HOST_TOOLS_PORT, '127.0.0.1', () => {
    process.stdout.write(JSON.stringify({ ready: true }) + '\n');
  });
}

main();
