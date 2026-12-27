import { describe, expect, it } from 'vitest';
import {
  isDesktopLink,
  isExtensionLinkProtocol,
  RECIPE_LINK_PREFIX,
  recipeLinkConfig,
} from './productLinks';

describe('PartiCraft links', () => {
  it('writes product recipe links and reads saved links from earlier versions', () => {
    expect(RECIPE_LINK_PREFIX).toBe('particraft://recipe?config=');
    expect(recipeLinkConfig('particraft://recipe?config=abc+x')).toBe('abc+x');
    expect(recipeLinkConfig('tianix://recipe?config=legacy')).toBe('legacy');
  });

  it('rejects empty recipes and unrelated desktop or extension schemes', () => {
    expect(recipeLinkConfig('particraft://recipe?config=')).toBeNull();
    expect(recipeLinkConfig('https://recipe?config=abc')).toBeNull();
    expect(isDesktopLink('particraft://new-session')).toBe(true);
    expect(isDesktopLink('tianix://new-session')).toBe(true);
    expect(isDesktopLink('particraft-example://new-session')).toBe(false);
    expect(isExtensionLinkProtocol('particraft:')).toBe(true);
    expect(isExtensionLinkProtocol('https:')).toBe(false);
  });
});
