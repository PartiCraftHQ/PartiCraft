// CPU-only system icons. The approved 512 and optically widened 24 are reference layers.
const fs = require('node:fs');
const path = require('node:path');
const sharp = require('sharp');
const { primary, accent } = require('./particraft-paths.json');
const branding = path.resolve(__dirname, '../../../../assets/branding');
const colors = require(path.join(branding, 'brand.json'));
const brand = (file) => path.join(branding, file);
const write = (data, ...files) => files.forEach((file) => fs.writeFileSync(file, data));

function sticker(edge) {
  // Center the visible bounds (24.5..373.2, 24.5..356.6), preserving the original aspect.
  return `<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <g transform="translate(256 256) scale(1.216) translate(-198.85 -190.55)">
    <path fill="#fff" stroke="#fff" stroke-width="${((2 * edge) / 1.216).toFixed(3)}" stroke-linejoin="round" d="${primary}${accent}"/>
    <path fill="${colors.primary}" d="${primary}"/>
    <path fill="${colors.accent}" d="${accent}"/>
  </g>
</svg>
`;
}

function ico(layers, sizes) {
  const header = Buffer.alloc(6 + 16 * sizes.length);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(sizes.length, 4);
  let offset = header.length;
  for (const [index, size] of sizes.entries()) {
    const pos = 6 + index * 16;
    header[pos] = header[pos + 1] = size % 256;
    header.writeUInt16LE(1, pos + 4);
    header.writeUInt16LE(32, pos + 6);
    header.writeUInt32LE(layers[size].length, pos + 8);
    header.writeUInt32LE(offset, pos + 12);
    offset += layers[size].length;
  }
  return Buffer.concat([header, ...sizes.map((size) => layers[size])]);
}

function chunk(type, data) {
  const header = Buffer.alloc(8);
  header.write(type);
  header.writeUInt32BE(data.length + 8, 4);
  return Buffer.concat([header, data]);
}

// Area-average premultiplied coverage to avoid a gray fringe at fractional white edges.
async function raster(svg, size) {
  const side = size === 48 ? 2064 : 2048;
  const pixels = await sharp(Buffer.from(svg), { density: (side * 72) / 512 })
    .raw()
    .toBuffer();
  const output = Buffer.alloc(size * size * 4);
  const step = side / size;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      let r = 0,
        g = 0,
        b = 0,
        a = 0;
      for (let row = 0; row < step; row++) {
        let j = ((y * step + row) * side + x * step) * 4;
        for (let col = 0; col < step; col++, j += 4) {
          const weight = pixels[j + 3];
          r += pixels[j] * weight;
          g += pixels[j + 1] * weight;
          b += pixels[j + 2] * weight;
          a += weight;
        }
      }
      const k = (y * size + x) * 4;
      if (a) {
        output[k] = Math.round(r / a);
        output[k + 1] = Math.round(g / a);
        output[k + 2] = Math.round(b / a);
        output[k + 3] = Math.round(a / (step * step));
      }
    }
  }
  return sharp(output, { raw: { width: size, height: size, channels: 4 } })
    .png()
    .toBuffer();
}

async function main() {
  process.chdir(__dirname);
  const artwork = sticker(11.5);
  write(artwork, 'icon.svg', 'glyph.svg', brand('particraft.svg'), brand('tianix.svg'));
  const layers = {
    24: fs.readFileSync(brand('tianix-24.png')),
    512: fs.readFileSync(brand('particraft-512.png')),
  };
  // White edge widths in device pixels. Keep the negative space open at small sizes.
  const edges = { 16: 0.72, 32: 0.98, 48: 1.15 };
  const sizes = [16, 24, 32, 48, 64, 128, 256];
  for (const size of [...sizes, 1024]) {
    if (layers[size]) continue;
    const svg = edges[size] ? sticker((edges[size] * 512) / size) : artwork;
    layers[size] = await raster(svg, size);
    if (size !== 48 && size <= 256) write(layers[size], brand(`tianix-${size}.png`));
  }
  write(layers[256], 'icon.png', 'icon-preview.png', brand('particraft-256.png'));
  write(layers[512], 'icon-512.png', 'icon@2x.png', brand('tianix-512.png'));
  for (const name of ['iconTemplate', 'iconTemplateUpdate']) {
    write(layers[32], name + '.png');
    write(layers[64], name + '@2x.png');
  }
  write(
    ico(layers, sizes),
    'icon.ico',
    'particraft.ico',
    brand('particraft.ico'),
    brand('tianix.ico')
  );
  const mac = {
    icp4: 16,
    icp5: 32,
    icp6: 64,
    ic07: 128,
    ic08: 256,
    ic09: 512,
    ic10: 1024,
    ic11: 32,
    ic12: 64,
    ic13: 256,
    ic14: 512,
  };
  const icons = Object.entries(mac).map(([type, size]) => chunk(type, layers[size]));
  write(chunk('icns', Buffer.concat(icons)), 'icon.icns');
  await sharp(Buffer.from(artwork))
    .flatten({ background: '#fff' })
    .gif()
    .toFile(brand('setup.gif'));
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
