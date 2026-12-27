import { describe, expect, it } from 'vitest';
import bundledExtensions from './bundled-extensions.json';

describe('PartiCraft distribution extension boundary', () => {
  it('only exposes the scoped document builtin and no executable paths', () => {
    // Only the main-process workflow bridge owns the trusted runtime command.
    // The document builtin is safe because the session allowlist contains only
    // DOCX/XLSX/PDF operations; a renderer catalog must not re-introduce an
    // unrestricted terminal or an arbitrary executable path.
    expect(bundledExtensions).toHaveLength(1);
    expect(bundledExtensions[0]).toMatchObject({
      id: 'computercontroller',
      type: 'builtin',
      available_tools: ['docx_tool', 'xlsx_tool', 'pdf_tool'],
    });
    expect(bundledExtensions[0]).not.toHaveProperty('cmd');
    expect(bundledExtensions[0]).not.toHaveProperty('uri');
  });
});
