// Host login uses relay placeholders; container login uses the agent's own credentials.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { settingsSection, updateJsonFile } from './json-settings.mjs';
import { Agent, CredentialMode, Provider, RELAY_URL } from './protocol.mjs';
import { configureHostTools } from './tool-config.mjs';

const AuthMode = Object.freeze({ HOST: 'host', CONTAINER: 'container' });

/** Create the JWT-shaped placeholder required by Pi's Codex provider. */
function codexPlaceholderToken() {
  const claims = {
    'https://api.openai.com/auth': { chatgpt_account_id: 'agentbox-placeholder' },
  };
  const encodedClaims = Buffer.from(JSON.stringify(claims)).toString('base64url');
  return `e30.${encodedClaims}.placeholder`;
}

/** Route Pi through the model relay while preserving unrelated settings. */
function configurePi(home, provider) {
  const directory = path.join(home, '.pi', 'agent');
  fs.mkdirSync(directory, { recursive: true });

  updateJsonFile(path.join(directory, 'models.json'), settings => {
    const providers = settingsSection(settings, 'providers');
    providers[provider] = {
      baseUrl: RELAY_URL + (provider === Provider.OPENAI ? '/v1' : ''),
      apiKey: provider === Provider.OPENAI ? 'agentbox-placeholder' : codexPlaceholderToken(),
    };
  });

  updateJsonFile(path.join(directory, 'settings.json'), settings => {
    settings.transport = 'sse';
    settings.defaultProvider = provider;
  });
}

/** Build Codex overrides for Docker isolation and the selected login mode. */
function codexArguments(useHostLogin) {
  const settings = ['sandbox_mode="danger-full-access"'];
  if (useHostLogin) {
    settings.push(
      'model_provider="agentbox"',
      'model_providers.agentbox.name="Host ChatGPT login"',
      `model_providers.agentbox.base_url="${RELAY_URL}/v1"`,
      'model_providers.agentbox.wire_api="responses"',
      'model_providers.agentbox.requires_openai_auth=false',
      'model_providers.agentbox.supports_websockets=false',
    );
  } else {
    // Containers have no desktop keychain; save native login in the persistent home.
    settings.push('cli_auth_credentials_store="file"');
  }

  return settings.flatMap(setting => ['-c', setting]);
}

/** Give Claude a relay address and a placeholder for its selected auth mode. */
function configureClaude(environment, mode) {
  environment.ANTHROPIC_BASE_URL = RELAY_URL;
  if (mode === CredentialMode.OAUTH) {
    environment.CLAUDE_CODE_OAUTH_TOKEN = 'sk-ant-oat01-agentbox-placeholder';
  } else {
    environment.ANTHROPIC_API_KEY = 'sk-ant-agentbox-placeholder';
  }
}

/** Prepare the guest environment and arguments without changing user CLI arguments. */
export function configureAgent(agent, provider, mode, argumentsToForward, home = os.homedir()) {
  const environment = { ...process.env };
  const useHostLogin = provider !== AuthMode.CONTAINER;
  let extraArguments = [];

  switch (agent) {
    case Agent.PI:
      if (useHostLogin) {
        configurePi(home, provider);
      }
      break;

    case Agent.CODEX:
      extraArguments = codexArguments(useHostLogin);
      break;

    case Agent.CLAUDE:
      if (useHostLogin) {
        configureClaude(environment, mode);
      }
      break;
    default:
      throw new Error('Unknown agent');
  }

  if (environment.AGENTBOX_HOST_TOOLS === '1') {
    extraArguments.push(...configureHostTools(agent, home));
  }

  return { environment, arguments: [...extraArguments, ...argumentsToForward] };
}
