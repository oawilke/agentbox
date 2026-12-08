// Guest entrypoint: configure the selected CLI, then attach it to the terminal.
import { spawn } from 'node:child_process';
import { configureAgent } from './agent-config.mjs';

/** Start the chosen agent and preserve its exit code or interrupt status. */
function main() {
  const [agent, provider, mode, ...argumentsToForward] = process.argv.slice(2);
  const configuration = configureAgent(agent, provider, mode, argumentsToForward);
  const cli = spawn(agent, configuration.arguments, {
    stdio: 'inherit',
    env: configuration.environment,
  });
  cli.on('exit', (code, signal) => {
    if (code !== null) {
      process.exit(code);
    }
    process.exit(signal === 'SIGINT' ? 130 : 1);
  });
  cli.on('error', error => {
    console.error(error.message);
    process.exit(1);
  });
}

main();
