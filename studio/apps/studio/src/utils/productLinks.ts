export const PRODUCT_LINK_SCHEME = 'particraft';
const LEGACY_DESKTOP_SCHEME = 'tianix';

export function isDesktopLink(value: string): boolean {
  return [PRODUCT_LINK_SCHEME, LEGACY_DESKTOP_SCHEME].some((scheme) =>
    value.startsWith(`${scheme}://`)
  );
}

export const RECIPE_LINK_PREFIX = `${PRODUCT_LINK_SCHEME}://recipe?config=`;

export function recipeLinkConfig(value: string): string | null {
  const url = value.trim();
  const schemes = [PRODUCT_LINK_SCHEME, LEGACY_DESKTOP_SCHEME];
  for (const scheme of schemes) {
    const prefix = `${scheme}://recipe?config=`;
    if (url.startsWith(prefix)) return url.slice(prefix.length) || null;
  }
  return null;
}

export function isExtensionLinkProtocol(protocol: string): boolean {
  return [PRODUCT_LINK_SCHEME, LEGACY_DESKTOP_SCHEME].some(
    (scheme) => protocol === `${scheme}:`
  );
}
