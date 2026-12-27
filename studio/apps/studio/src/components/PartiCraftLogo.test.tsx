import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { inflateSync } from 'node:zlib';
import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import paths from '../images/particraft-paths.json';
import { applyThemeTokens } from '../theme/theme-tokens';
import { PartiCraftLogo, PartiCraftMark } from './PartiCraftLogo';
import { TianixMark } from './TianixMark';

const image = (name: string) => readFileSync(resolve('src/images', name));
const brand = (name: string) => readFileSync(resolve('../../assets/branding', name));
const css = readFileSync(resolve('src/styles/main.css'), 'utf8');
const darkRule = css.match(/\.dark\s*\{[^{}]*--pc-wing:[^{}]*\}/)?.[0] ?? '';

function luminance(hex: string) {
  const [r, g, b] = [1, 3, 5].map((offset) => {
    const v = parseInt(hex.slice(offset, offset + 2), 16) / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

afterEach(cleanup);

describe('PartiCraft artwork', () => {
  it.each([
    ['light', '#F1F2F5', '#FFFFFF', false],
    ['paper', '#ECE8DF', '#FAF8F3', false],
    ['slate', '#111317', '#171A1F', true],
    ['dark', '#131417', '#1B1D22', true],
  ] as const)('preserves aspect and both wings in %s', (theme, shell, panel, dark) => {
    applyThemeTokens(theme);
    expect(document.documentElement.classList.contains('dark')).toBe(dark);
    const { container } = render(
      <>
        <PartiCraftLogo />
        <TianixMark />
        <PartiCraftMark />
      </>
    );
    const logos = [...container.querySelectorAll('svg')];
    expect(logos.map((svg) => svg.getAttribute('viewBox'))).toEqual([
      '0 0 1485 381',
      '0 0 398 381',
      '0 0 398 381',
    ]);
    for (const svg of logos) {
      expect(svg.getAttribute('preserveAspectRatio')).toMatch(/ meet$/);
      expect(svg.outerHTML).not.toMatch(/invert|brightness|<image|stroke=/);
      expect(svg.children[0]).toHaveAttribute('fill', 'var(--pc-wing, #212D39)');
      expect(svg.children[1]).toHaveAttribute('fill', 'var(--pc-wing-blue, #126AF0)');
    }
    expect(logos[0].children[2]).toHaveAttribute('fill', 'var(--pc-wordmark, #212D39)');
    const style = document.createElement('style');
    style.textContent = darkRule;
    document.head.append(style);
    const root = getComputedStyle(document.documentElement);
    const color = (name: string, fallback: string) =>
      root.getPropertyValue(name).trim() || fallback;
    const wing = color('--pc-wing', '#212D39');
    expect(wing).toBe(dark ? '#F2F5FA' : '#212D39');
    expect(color('--pc-wing-blue', '#126AF0')).toBe(dark ? '#267BFF' : '#126AF0');
    expect(color('--pc-wordmark', '#212D39')).toBe(dark ? '#FFFFFF' : '#212D39');
    style.remove();
    for (const background of [shell, panel]) {
      const a = luminance(wing) + 0.05;
      const b = luminance(background) + 0.05;
      expect(Math.max(a / b, b / a)).toBeGreaterThan(11);
    }
  });

  it('uses the two canonical outlines for every system SVG', () => {
    const svg = brand('particraft.svg').toString();
    for (const copy of [brand('tianix.svg'), image('glyph.svg'), image('icon.svg')]) {
      expect(copy.toString()).toBe(svg);
    }
    expect(svg).toContain(paths.primary);
    expect(svg).toContain(paths.accent);
    expect(svg).not.toMatch(/<(circle|text|image|rect)\b|244B6B|72C0DE/i);
    expect(svg.match(/<path /g)).toHaveLength(3);
  });

  it('ships seven complete RGBA PNG layers in every ICO', () => {
    const ico = brand('particraft.ico');
    for (const copy of [brand('tianix.ico'), image('icon.ico'), image('particraft.ico')]) {
      expect(copy.equals(ico)).toBe(true);
    }
    expect(ico.subarray(0, 6).toString('hex')).toBe('000001000700');
    let offset = 6 + 7 * 16;
    [16, 24, 32, 48, 64, 128, 256].forEach((size, index) => {
      const entry = 6 + index * 16;
      expect(ico[entry] || 256).toBe(size);
      expect(ico[entry + 1] || 256).toBe(size);
      expect(ico.readUInt16LE(entry + 6)).toBe(32);
      expect(ico.readUInt32LE(entry + 12)).toBe(offset);
      const png = ico.subarray(offset, offset + ico.readUInt32LE(entry + 8));
      expect(png.subarray(0, 8).toString('hex')).toBe('89504e470d0a1a0a');
      expect(png.readUInt32BE(16)).toBe(size);
      expect(png.readUInt32BE(20)).toBe(size);
      expect(png.readUInt16BE(24)).toBe(0x0806);
      const chunks: Buffer[] = [];
      for (let pos = 8; pos < png.length;) {
        const end = pos + 8 + png.readUInt32BE(pos);
        if (png.toString('ascii', pos + 4, pos + 8) === 'IDAT')
          chunks.push(png.subarray(pos + 8, end));
        pos = end + 4;
      }
      expect(inflateSync(Buffer.concat(chunks))).toHaveLength(size * (4 * size + 1));
      expect(png.subarray(-8).toString('hex')).toBe('49454e44ae426082');
      if (size !== 48) expect(brand(`tianix-${size}.png`).equals(png)).toBe(true);
      offset += png.length;
    });
    expect(offset).toBe(ico.length);
    for (const name of ['iconTemplate', 'iconTemplateUpdate']) {
      expect(image(name + '.png').equals(brand('tianix-32.png'))).toBe(true);
      expect(image(name + '@2x.png').equals(brand('tianix-64.png'))).toBe(true);
    }
  });
});
