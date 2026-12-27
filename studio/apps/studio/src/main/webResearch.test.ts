import { describe, expect, it, vi } from 'vitest';

vi.mock('electron', () => ({
  BrowserWindow: {
    getAllWindows: () => [],
  },
  session: {
    fromPartition: vi.fn(),
  },
}));

import {
  assertPublicWebUrl,
  fetchWebPage,
  decodeBingRedirectUrl,
  hasQueryOverlap,
  isPrivateOrLocalHostname,
} from './webResearch';

describe('webResearch security and URL helpers', () => {
  it('blocks private, loopback, and non-HTTP URLs while allowing public URLs', () => {
    expect(assertPublicWebUrl('https://www.simman2008.dk/KCS/kcs.html').hostname).toBe(
      'www.simman2008.dk'
    );
    expect(isPrivateOrLocalHostname('127.0.0.1')).toBe(true);
    expect(isPrivateOrLocalHostname('localhost')).toBe(true);
    expect(isPrivateOrLocalHostname('192.168.0.10')).toBe(true);
    expect(isPrivateOrLocalHostname('172.20.0.1')).toBe(true);
    expect(isPrivateOrLocalHostname('10.1.2.3')).toBe(true);
    expect(() => assertPublicWebUrl('file:///C:/Windows/system.ini')).toThrow();
    expect(() => assertPublicWebUrl('http://127.0.0.1:9222/json')).toThrow();
  });

  it('decodes Bing /ck/a tracking URLs to direct target links', () => {
    const target = 'https://en.wikipedia.org/wiki/Container_ship';
    const b64url = Buffer.from(target, 'utf8')
      .toString('base64')
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/g, '');
    const wrapped = `https://cn.bing.com/ck/a?!&&p=abc&u=a1${b64url}&ntb=1`;
    expect(decodeBingRedirectUrl(wrapped)).toBe(target);
  });

  it('rejects poisoned search results that have zero overlap with query tokens', () => {
    expect(
      hasQueryOverlap('KCS container ship dimensions', [
        { title: 'Install Visio | Microsoft Learn', snippet: 'Download Office 365 installer' },
      ])
    ).toBe(false);
    expect(
      hasQueryOverlap('KRISO container ship KCS dimensions benchmark', [
        { title: 'OpenAI | Research & Deployment', snippet: 'Safety benchmark evaluations' },
      ])
    ).toBe(false);
    expect(
      hasQueryOverlap('KCS container ship dimensions', [
        { title: 'KRISO Container Ship (KCS)', snippet: 'Principal dimensions Lpp = 230 m' },
      ])
    ).toBe(true);
  });
});

it.each(['obj', 'OBJ'])('skips %s attachments before creating a browser', async (suffix) => {
  const result = await fetchWebPage(`https://example.org/model.${suffix}?download=1`);
  expect(result.ok).toBe(true);
  expect(result.summary).toContain('跳过');
});
