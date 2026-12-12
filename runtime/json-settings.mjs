// Shared settings writes preserve unrelated fields and never expose partial JSON.
import { randomUUID } from 'node:crypto';
import fs from 'node:fs';

const PRIVATE_FILE_MODE = 0o600; // Owner read/write only.

function requireObject(value, label) {
  // JSON.stringify silently drops named properties added to arrays.
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`Expected a JSON object in ${label}.`);
  }
  return value;
}

/** Create a missing section without replacing existing user settings. */
export function settingsSection(settings, name) {
  settings[name] ??= {};
  return requireObject(settings[name], name);
}

/** Apply an edit and atomically replace a private JSON settings file. */
export function updateJsonFile(filename, update) {
  const settings = fs.existsSync(filename)
    ? JSON.parse(fs.readFileSync(filename, 'utf8'))
    : {};
  update(requireObject(settings, filename));

  // Guest homes persist across containers, which often reuse process IDs.
  const temporary = `${filename}.agentbox-${randomUUID()}`;
  try {
    const content = JSON.stringify(settings, null, 2);
    fs.writeFileSync(temporary, content, { flag: 'wx', mode: PRIVATE_FILE_MODE });
    fs.renameSync(temporary, filename);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}
