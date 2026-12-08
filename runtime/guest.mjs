// Guest entrypoint: connect a loopback listener to the host over stdio.
import http2 from 'node:http2';
import { Duplex } from 'node:stream';
import { createGuestListener } from './guest-relay.mjs';
import { RELAY_PORT } from './protocol.mjs';

/** Notify the host after the guest's HTTP listener starts accepting requests. */
function announceReadiness(relay) {
  const ready = relay.request({ ':method': 'GET', ':path': '/ready' });
  ready.resume();
  ready.end();
}

/** Attach the guest HTTP server to the stdio relay. */
function main() {
  const port = Number(process.argv[2] || RELAY_PORT);
  const transport = Duplex.from({ readable: process.stdin, writable: process.stdout });
  const relay = http2.connect('http://agentbox', { createConnection: () => transport });
  const listener = createGuestListener(relay);

  relay.on('error', () => process.exit(1));
  relay.on('close', () => process.exit(0));
  listener.on('error', () => process.exit(1));
  relay.on('connect', () => {
    listener.listen(port, '127.0.0.1', () => announceReadiness(relay));
  });
}

main();
