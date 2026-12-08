// Host-only authentication. These headers must never travel to the guest.
import { execFileSync } from 'node:child_process';

const TOKEN_REFRESH_INTERVAL_MS = 60_000;
const PI_AUTH_TIMEOUT_MS = 45_000;
const OPENAI_PROVIDERS = ['openai', 'openai-codex'];

/** Prefer Claude OAuth, falling back to the host's Anthropic API key. */
function claudeAuth(environment) {
  const token = environment.CLAUDE_CODE_OAUTH_TOKEN;
  const key = environment.ANTHROPIC_API_KEY;
  if (!token && !key) {
    throw new Error(
      'Set CLAUDE_CODE_OAUTH_TOKEN (from host claude setup-token) or ANTHROPIC_API_KEY on the host.',
    );
  }
  return {
    provider: 'anthropic',
    mode: token ? 'oauth' : 'key',
    /** Build headers on the host; callers must never send them to the guest. */
    headers() {
      if (token) {
        return { authorization: `Bearer ${token}` };
      }
      return { 'x-api-key': key };
    },
  };
}

/** Let Pi read and refresh its token without exposing authentication errors. */
function readPiToken(executable, provider) {
  const argumentsToPi = [
    'auth', 'print-bearer-token', '--provider', provider, '--min-expiry', '2m',
  ];
  // Pi's stderr can contain secrets. Report a safe error in the caller instead.
  return execFileSync(executable, argumentsToPi, {
    cwd: '/',
    encoding: 'utf8',
    timeout: PI_AUTH_TIMEOUT_MS,
    stdio: ['ignore', 'pipe', 'ignore'],
  }).trim();
}

/** Read the account ID required by the ChatGPT Codex endpoint. */
function codexAccountId(token) {
  const encodedClaims = token.split('.')[1];
  const claims = JSON.parse(Buffer.from(encodedClaims, 'base64url').toString());
  const accountId = claims['https://api.openai.com/auth']?.chatgpt_account_id;
  if (!accountId) {
    throw new Error('Missing account ID.');
  }
  return accountId;
}

/** Keep one provider's host credential fresh between model requests. */
function refreshingPiAuth(environment, provider, initialToken) {
  let token = initialToken;
  let refreshAt = Date.now() + TOKEN_REFRESH_INTERVAL_MS;
  return {
    provider,
    mode: 'oauth',
    /** Refresh through Pi when needed and attach the provider's account header. */
    headers() {
      if (Date.now() >= refreshAt) {
        token = readPiToken(environment.AGENTBOX_HOST_PI, provider);
        refreshAt = Date.now() + TOKEN_REFRESH_INTERVAL_MS;
      }
      const headers = { authorization: `Bearer ${token}` };
      if (provider === 'openai-codex') {
        headers['chatgpt-account-id'] = codexAccountId(token);
      }
      return headers;
    },
  };
}

/** Use the requested Pi provider, or try the supported providers in order. */
function piAuth(environment) {
  const providers = environment.AGENTBOX_PROVIDER
    ? [environment.AGENTBOX_PROVIDER]
    : OPENAI_PROVIDERS;

  for (const provider of providers) {
    if (!OPENAI_PROVIDERS.includes(provider)) {
      throw new Error('Unknown AGENTBOX_PROVIDER.');
    }
    let token;
    try {
      token = readPiToken(environment.AGENTBOX_HOST_PI, provider);
    } catch {
      continue;
    }
    if (token) {
      return refreshingPiAuth(environment, provider, token);
    }
  }
  throw new Error(
    'Host Pi could not resolve a ChatGPT login. Check pi auth check --provider openai '
    + '(or openai-codex) and update Pi if its auth helpers are missing.',
  );
}

/** Select the host credential source for the chosen agent. */
export function resolveHostAuth(agent, environment = process.env) {
  if (agent === 'claude') {
    return claudeAuth(environment);
  }
  return piAuth(environment);
}
