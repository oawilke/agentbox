// Agent and credential values shared by the host and guest runtimes.
export const Agent = Object.freeze({ PI: 'pi', CODEX: 'codex', CLAUDE: 'claude' });
export const CredentialMode = Object.freeze({ OAUTH: 'oauth', KEY: 'key', NATIVE: 'native' });
export const Provider = Object.freeze({
  OPENAI: 'openai',
  OPENAI_CODEX: 'openai-codex',
  ANTHROPIC: 'anthropic',
});

export const RELAY_PORT = 7349;
export const RELAY_URL = `http://127.0.0.1:${RELAY_PORT}`;
export const HOST_TOOLS_PORT = 7350;
export const HOST_TOOLS_URL = `http://127.0.0.1:${HOST_TOOLS_PORT}/host-tools`;

// Fifteen minutes for human approval, five for execution, one for transport.
export const HOST_TOOL_TIMEOUT_SECONDS = 21 * 60;

const ANTHROPIC_PATHS = [
  '/v1/messages',
  '/v1/messages?beta=true',
  '/v1/messages/count_tokens',
  '/v1/messages/count_tokens?beta=true',
];

/** Resolve only allowlisted provider routes; guest headers cannot choose a host. */
export function destination(provider, requestPath) {
  switch (provider) {
    case Provider.ANTHROPIC:
      if (ANTHROPIC_PATHS.includes(requestPath)) {
        return 'https://api.anthropic.com' + requestPath;
      }
      break;
    case Provider.OPENAI:
      if (requestPath === '/v1/responses') {
        return 'https://api.openai.com/v1/responses';
      }
      break;
    case Provider.OPENAI_CODEX:
      if (requestPath === '/codex/responses' || requestPath === '/v1/responses') {
        return 'https://chatgpt.com/backend-api/codex/responses';
      }
      break;
  }
}

export const REQUEST_HEADERS = [
  'content-encoding', 'anthropic-version', 'anthropic-beta', 'openai-beta',
  'session_id', 'session-id', 'x-client-request-id', 'originator', 'user-agent',
  'x-codex-turn-state', 'x-codex-turn-metadata', 'x-client-version',
];

export const RESPONSE_HEADERS = [
  'content-type', 'x-request-id', 'retry-after', 'x-codex-turn-state',
];

/** Copy only string-valued headers explicitly allowed by the caller. */
export function selectHeaders(headers, allowedNames) {
  const selected = {};
  for (const name of allowedNames) {
    if (typeof headers[name] === 'string') {
      selected[name] = headers[name];
    }
  }
  return selected;
}
