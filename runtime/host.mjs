// Host entrypoint: resolve credentials and attach the relay to Docker exec.
import { spawn } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { resolveHostAuth } from './auth.mjs';
import { serve } from './host-relay.mjs';

export { destination } from './protocol.mjs';
export { serve } from './host-relay.mjs';

/** Start the guest transport and announce readiness once its listener is available. */
function main() {
  const [agent, containerId] = process.argv.slice(2);
  const auth = resolveHostAuth(agent);

  const child = spawn(process.env.AGENTBOX_DOCKER, [
    'exec', '-i', containerId, 'node', '/opt/agentbox/runtime/guest.mjs',
  ], {
    cwd: '/',
    stdio: ['pipe', 'pipe', 'inherit'],
  });
  child.on('error', () => process.exit(1));
  child.on('exit', code => process.exit(code ?? 1));

  let announcedReady = false;
  serve(child, auth, () => {
    if (!announcedReady) {
      console.log(`${auth.provider} ${auth.mode}`);
      announcedReady = true;
    }
  });

  process.on('SIGTERM', () => {
    child.kill();
    process.exit();
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    main();
  } catch (error) {
    console.error(`agentbox: ${error.message}`);
    process.exit(1);
  }
}
