// Guest-side MCP server. It requests host actions but cannot approve or execute them.
import { readFileSync } from 'node:fs';
import http from 'node:http';
import readline from 'node:readline';
import { pathToFileURL } from 'node:url';
import { HOST_TOOL_TIMEOUT_SECONDS, HOST_TOOLS_URL } from '../protocol.mjs';

const GrantScope = Object.freeze({ SESSION: 'session', PERMANENT: 'permanent' });
const RequestKind = Object.freeze({ COMMAND: 'command', DIRECTORY: 'directory' });
const RequestStatus = Object.freeze({
  PENDING: 'pending',
  RUNNING: 'running',
  APPROVED: 'approved',
  DENIED: 'denied',
  COMPLETED: 'completed',
  FAILED: 'failed',
  EXPIRED: 'expired',
});

const SUPPORTED_PROTOCOL_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
const FAILED_STATUSES = [RequestStatus.DENIED, RequestStatus.EXPIRED, RequestStatus.FAILED];
const REASON_SCHEMA = {
  type: 'string',
  minLength: 1,
  maxLength: 2000,
  description: 'Concrete reason this is needed for the user’s task.',
};

// Keep prose readable in Markdown and send a single paragraph over MCP.
function readInstructions(filename) {
  const markdown = readFileSync(new URL(filename, import.meta.url), 'utf8');
  return markdown.trim().replace(/[\r\n]+/g, ' ');
}

const SERVER_INSTRUCTIONS = readInstructions('server-instructions.md');

export const TOOLS = [
  {
    name: 'request_directory_access',
    description: readInstructions('request-directory-access.md'),
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['path', 'reason'],
      properties: {
        path: {
          type: 'string',
          description: 'Specific host directory. Relative paths such as ../B1 resolve from the Agentbox '
            + 'launch/project directory, not host_command_root.',
        },
        name: {
          type: 'string',
          pattern: '^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$',
          description: 'Link name under /linked; defaults to the folder name.',
        },
        writable: { type: 'boolean', default: false },
        scope: { type: 'string', enum: Object.values(GrantScope), default: GrantScope.SESSION },
        reason: REASON_SCHEMA,
      },
    },
    annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: true },
  },
  {
    name: 'run_host_command',
    description: readInstructions('run-host-command.md'),
    inputSchema: {
      type: 'object',
      additionalProperties: false,
      required: ['argv', 'reason'],
      properties: {
        argv: { type: 'array', minItems: 1, maxItems: 128, items: { type: 'string' } },
        cwd: {
          type: 'string',
          description: 'Optional absolute HOST directory; omit to use the configured root.',
        },
        timeout_seconds: { type: 'integer', minimum: 1, maximum: 300, default: 60 },
        reason: REASON_SCHEMA,
      },
    },
    annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: true },
  },
];

/** Write one MCP response or notification without mixing in diagnostic output. */
function writeMessage(message) {
  process.stdout.write(JSON.stringify(message) + '\n');
}

/** Collect and decode the gateway's JSON response. */
async function readHostResponse(response) {
  const chunks = [];
  for await (const chunk of response) {
    chunks.push(chunk);
  }

  const result = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  if (response.statusCode !== 200) {
    throw new Error(result.error || 'Host bridge unavailable.');
  }
  return result;
}

/** Send a gateway request with enough time for its expected host operation. */
function hostRequest(message, timeoutSeconds = 10) {
  // Native HTTP avoids fetch's shorter headers timeout during approval waits.
  return new Promise((resolve, reject) => {
    const request = http.request(HOST_TOOLS_URL, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
    }, response => resolve(readHostResponse(response)));

    request.on('error', reject);
    request.setTimeout(timeoutSeconds * 1000, () => {
      request.destroy(new Error('Host request timed out.'));
    });

    request.end(JSON.stringify(message));
  });
}

/** Send approval progress when the MCP client supplied a progress token. */
function reportProgress(token, progress, message) {
  if (token === undefined) {
    return;
  }
  writeMessage({
    jsonrpc: '2.0',
    method: 'notifications/progress',
    params: { progressToken: token, progress, total: 1, message },
  });
}

/** Submit one action and keep this call open until its host result arrives. */
async function requestHostAction(kind, argumentsToTool, progressToken) {
  const pending = await hostRequest({
    operation: 'submit',
    kind,
    arguments: argumentsToTool,
  });

  reportProgress(
    progressToken, 0,
    'Awaiting HOST approval. Review the host popup, or use another host terminal: agentbox approvals --watch.',
  );

  const result = await hostRequest({
    operation: 'wait',
    request_id: pending.request_id,
  }, HOST_TOOL_TIMEOUT_SECONDS);

  reportProgress(progressToken, 1, `Host request ${result.status}.`);
  return result;
}

/** Reject unknown tools before submitting anything to the host. */
function requestKind(name) {
  switch (name) {
    case 'request_directory_access':
      return RequestKind.DIRECTORY;
    case 'run_host_command':
      return RequestKind.COMMAND;
    default:
      throw new Error('Unknown Agentbox host tool.');
  }
}

/** Return tool errors as MCP content so the agent can explain the failure. */
async function callTool(params) {
  try {
    const kind = requestKind(params?.name);
    const result = await requestHostAction(kind, params.arguments || {}, params._meta?.progressToken);

    return {
      isError: FAILED_STATUSES.includes(result.status),
      content: [{ type: 'text', text: JSON.stringify(result) }],
    };
  } catch (error) {
    return {
      isError: true,
      content: [{ type: 'text', text: error.message }],
    };
  }
}

/** Negotiate the MCP version and describe the approval workflow. */
function initializeClient(requestedVersion) {
  const protocolVersion = SUPPORTED_PROTOCOL_VERSIONS.includes(requestedVersion)
    ? requestedVersion
    : '2025-03-26';
  return {
    protocolVersion,
    capabilities: { tools: {} },
    serverInfo: { name: 'agentbox-host-tools', version: '1.1.0' },
    instructions: SERVER_INSTRUCTIONS,
  };
}

/** Answer one MCP request; notifications deliberately receive no response. */
async function handle(message) {
  if (!Object.hasOwn(message, 'id')) {
    return;
  }

  const response = { jsonrpc: '2.0', id: message.id };
  switch (message.method) {
    case 'initialize':
      response.result = initializeClient(message.params?.protocolVersion);
      break;
    case 'ping':
      response.result = {};
      break;
    case 'tools/list':
      response.result = { tools: TOOLS };
      break;
    case 'tools/call':
      response.result = await callTool(message.params);
      break;
    default:
      response.error = { code: -32601, message: 'Method not found.' };
  }

  writeMessage(response);
}

/** Parse a stdio message while allowing other tool calls to wait concurrently. */
function handleInputLine(line) {
  try {
    const message = JSON.parse(line);
    handle(message).catch(() => process.exit(1));
  } catch {
    writeMessage({
      jsonrpc: '2.0',
      id: null,
      error: { code: -32700, message: 'Parse error.' },
    });
  }
}

/** Start MCP stdio only when executed directly, keeping catalog imports harmless. */
function main() {
  const input = readline.createInterface({ input: process.stdin });
  input.on('line', handleInputLine);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main();
}
