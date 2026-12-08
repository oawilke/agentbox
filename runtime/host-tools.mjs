// Guest-side MCP server. It requests host actions but cannot approve or execute them.
import http from 'node:http';
import readline from 'node:readline';
import { pathToFileURL } from 'node:url';
import { HOST_TOOL_TIMEOUT_SECONDS, HOST_TOOLS_URL } from './protocol.mjs';

const SUPPORTED_PROTOCOL_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
const FAILED_STATUSES = ['denied', 'expired', 'failed'];
const REASON_SCHEMA = {
  type: 'string',
  minLength: 1,
  maxLength: 2000,
  description: 'Concrete reason this is needed for the user’s task.',
};

export const TOOLS = [
  {
    name: 'request_directory_access',
    description: 'Request access to a specific HOST directory only when required for the user’s task. '
      + 'Use the guest working directory and existing /linked folders first. Do NOT use this by default to explore more of '
      + 'the project, discover unrelated files, or broaden access speculatively. Give a concrete task-related reason. '
      + 'A person must approve on the host. A new mount restarts the container and resumes the saved session. '
      + 'The call waits for the decision automatically; do not poll or end the task merely because approval is pending. '
      + 'Session access lasts only until this launcher exits; permanent access survives later launches.',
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
        scope: { type: 'string', enum: ['session', 'permanent'], default: 'session' },
        reason: REASON_SCHEMA,
      },
    },
    annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: true },
  },
  {
    name: 'run_host_command',
    description: 'Request a command on the HOST, outside Docker, only when the task needs a host operation. '
      + 'Use the guest shell for ordinary project work. EVERY invocation requires a new single-use human approval, '
      + 'including repeats of an identical command. No approvals are saved. The default working directory is '
      + 'host_command_root from this project’s .agentbox/config.json, or the project directory if unset. '
      + 'Pass an argument array; there is no implicit shell. This call waits for human approval AND command execution, '
      + 'then returns the actual output and exit code. Keep the task active until the result arrives and report it. '
      + 'There is no separate status-fetch step. Do not resubmit a command just because approval is pending.',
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
function readHostResponse(response) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    response.on('data', chunk => chunks.push(chunk));
    response.on('error', reject);
    response.on('end', () => {
      try {
        const result = JSON.parse(Buffer.concat(chunks).toString('utf8'));
        if (response.statusCode !== 200) {
          throw new Error(result.error || 'Host bridge unavailable.');
        }
        resolve(result);
      } catch (error) {
        reject(error);
      }
    });
  });
}

/** Send a gateway request with enough time for its expected host operation. */
function hostRequest(message, timeoutSeconds = 10) {
  // Native HTTP avoids fetch's shorter headers timeout during approval waits.
  return new Promise((resolve, reject) => {
    const request = http.request(HOST_TOOLS_URL, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
    }, response => {
      readHostResponse(response).then(resolve, reject);
    });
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
async function requestHostAction(name, argumentsToTool, progressToken) {
  const pending = await hostRequest({
    operation: 'submit',
    kind: name === 'run_host_command' ? 'command' : 'directory',
    arguments: argumentsToTool,
  });
  reportProgress(
    progressToken, 0,
    'Awaiting HOST approval. Review in a separate host terminal: agentbox approvals --watch.',
  );
  const result = await hostRequest({
    operation: 'wait',
    request_id: pending.request_id,
  }, HOST_TOOL_TIMEOUT_SECONDS);
  reportProgress(progressToken, 1, `Host request ${result.status}.`);
  return result;
}

/** Dispatch a known tool and convert its result into MCP content. */
async function callTool(name, argumentsToTool, progressToken) {
  let result;
  switch (name) {
    case 'request_directory_access':
    case 'run_host_command':
      result = await requestHostAction(name, argumentsToTool, progressToken);
      break;
    case 'host_request_status':
      // Support cached old catalogs; this tool is no longer advertised.
      result = await hostRequest({
        operation: 'status',
        request_id: argumentsToTool.request_id,
      });
      break;
    default:
      throw new Error('Unknown Agentbox host tool.');
  }
  return {
    isError: FAILED_STATUSES.includes(result.status),
    content: [{ type: 'text', text: JSON.stringify(result) }],
  };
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
    instructions: 'Host operations always need approval in a separate host terminal. '
      + 'Request directory access only for a specific need in the user’s task, never for default exploration. '
      + 'Host tool calls wait and return their final results automatically. Do not conclude the task merely '
      + 'because approval is pending. Wait for the result, report the actual command output, and do not resubmit or poll.',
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
      try {
        response.result = await callTool(
          message.params?.name,
          message.params?.arguments || {},
          message.params?._meta?.progressToken,
        );
      } catch (error) {
        response.result = {
          isError: true,
          content: [{ type: 'text', text: error.message }],
        };
      }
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
