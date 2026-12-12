// Register guest-side MCP entrypoints; host paths and approval sockets stay private.
import fs from 'node:fs';
import path from 'node:path';
import { settingsSection, updateJsonFile } from './json-settings.mjs';
import { Agent, HOST_TOOL_TIMEOUT_SECONDS } from './protocol.mjs';

const HOST_TOOLS_SCRIPT = '/opt/agentbox/runtime/tools/host-tools.mjs';

/** Register Agentbox without replacing other MCP servers or settings. */
function addJsonServer(filename, timeout) {
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  updateJsonFile(filename, settings => {
    const servers = settingsSection(settings, 'mcpServers');
    servers.agentbox_host = {
      command: 'node',
      args: [HOST_TOOLS_SCRIPT],
      timeout,
    };
  });
}

/** Configure each agent's MCP format and return any required CLI flags. */
export function configureHostTools(agent, home) {
  switch (agent) {
    case Agent.PI:
      addJsonServer(path.join(home, '.pi', 'agent', 'mcp.json'), HOST_TOOL_TIMEOUT_SECONDS);
      return [];

    case Agent.CLAUDE:
      // Claude uses milliseconds; Pi and Codex use seconds.
      addJsonServer(path.join(home, '.claude.json'), HOST_TOOL_TIMEOUT_SECONDS * 1000);
      return [];

    case Agent.CODEX:
      return [
        '-c', 'mcp_servers.agentbox_host.command="node"',
        '-c', `mcp_servers.agentbox_host.args=["${HOST_TOOLS_SCRIPT}"]`,
        '-c', `mcp_servers.agentbox_host.tool_timeout_sec=${HOST_TOOL_TIMEOUT_SECONDS}`,
      ];
    default:
      return [];
  }
}
