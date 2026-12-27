// Compile every locale in one process. Starting the full CLI per locale added
// over a minute to a cold desktop start on Windows.
const fs = require('node:fs');
const path = require('node:path');
async function compile() {
  const { parse } = await import('@formatjs/icu-messageformat-parser');
  const source = path.resolve(__dirname, '../src/i18n/messages');
  const target = path.resolve(__dirname, '../src/i18n/compiled');
  fs.mkdirSync(target, { recursive: true });
  for (const file of fs.readdirSync(source).filter(name => name.endsWith('.json'))) {
    const entries = JSON.parse(fs.readFileSync(path.join(source, file), 'utf8'));
    const messages = {};
    for (const id of Object.keys(entries).sort()) {
      const message = entries[id].defaultMessage;
      if (typeof message !== 'string') throw new Error(`${file}: invalid message ${id}`);
      try { parse(message); } catch (error) { throw new Error(`${file}: ${id}: ${error.message}`); }
      messages[id] = message;
    }
    fs.writeFileSync(path.join(target, file), JSON.stringify(messages, null, 2) + '\n');
  }
}
compile().catch(error => { console.error(error); process.exitCode = 1; });
