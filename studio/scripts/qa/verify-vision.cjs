const fs = require('node:fs');
const path = require('node:path');

function envValue(name) {
  const line = fs.readFileSync(path.resolve(__dirname, '../../.env'), 'utf8')
    .split(/\r?\n/)
    .find((item) => item.startsWith(`${name}=`));
  return line?.slice(name.length + 1).trim();
}

const key = envValue('DEEPSEEK_API_KEY');
if (!key) throw new Error('DEEPSEEK_API_KEY is not configured in .env');
const filename = process.argv[2];
const bytes = filename
  ? fs.readFileSync(path.resolve(filename))
  : Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
if (bytes.length > 8 * 1024 * 1024) throw new Error('Vision input exceeds the 8 MiB inline limit');
const mime = filename && /\.jpe?g$/i.test(filename) ? 'image/jpeg' : 'image/png';

(async () => {
  const response = await fetch('https://api.deepseek.com/chat/completions', {
    method: 'POST',
    headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model: process.env.TIANIX_VISION_MODEL || 'deepseek-flash',
      messages: [{
        role: 'user',
        content: [
          { type: 'text', text: '请确认图片已接收，并用一句话描述可见内容；不要猜测看不清的数值。' },
          { type: 'image_url', image_url: { url: `data:${mime};base64,${bytes.toString('base64')}` } },
        ],
      }],
      max_tokens: 160,
      thinking: { type: 'disabled' },
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(`Vision API HTTP ${response.status}: ${payload.error?.message || 'request failed'}`);
  console.log(JSON.stringify({
    ok: true,
    model: payload.model,
    finish_reason: payload.choices?.[0]?.finish_reason,
    content: payload.choices?.[0]?.message?.content || '',
    usage: payload.usage,
  }, null, 2));
})().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
