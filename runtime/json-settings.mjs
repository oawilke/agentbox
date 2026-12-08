// Shared settings writes preserve unrelated fields and never expose partial JSON.
import fs from 'node:fs';

const PRIVATE_FILE_MODE = 0o600; // Owner read/write only.

/** Apply an edit and atomically replace a private JSON settings file. */
export function updateJsonFile(filename, update) {
  const settings = fs.existsSync(filename)
    ? JSON.parse(fs.readFileSync(filename, 'utf8'))
    : {};
  update(settings);

  const temporary = `${filename}.agentbox-${process.pid}`;
  const content = JSON.stringify(settings, null, 2);
  fs.writeFileSync(temporary, content, { flag: 'wx', mode: PRIVATE_FILE_MODE });
  try {
    fs.renameSync(temporary, filename);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}
