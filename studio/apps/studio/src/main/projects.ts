import { app } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import { ProjectRepository } from '../projects/projectRepository';
import { dataRoot } from '../tianix/bootstrap';

const PROJECTS_REGISTRY_FILE = 'mpm-projects.json';

/**
 * Store the project registry at the shared cross-version `dataRoot` so multiple
 * coexisting PartiCraft versions see the same user project list. If only a
 * legacy per-userData registry exists, non-destructively copy it forward.
 */
export function resolveSharedProjectsRegistryPath(
  sharedDataRoot: string | undefined,
  userDataDir: string
): string {
  const effectiveRoot = sharedDataRoot?.trim() || path.dirname(userDataDir);
  const sharedFile = path.join(effectiveRoot, PROJECTS_REGISTRY_FILE);

  if (!fs.existsSync(sharedFile)) {
    const legacyCandidates = [
      path.join(userDataDir, PROJECTS_REGISTRY_FILE),
      path.join(effectiveRoot, 'studio', PROJECTS_REGISTRY_FILE),
    ];
    for (const candidate of legacyCandidates) {
      if (
        path.resolve(candidate).toLowerCase() !== path.resolve(sharedFile).toLowerCase() &&
        fs.existsSync(candidate)
      ) {
        try {
          fs.mkdirSync(effectiveRoot, { recursive: true });
          fs.copyFileSync(candidate, sharedFile);
        } catch {
          return candidate;
        }
        break;
      }
    }
  }

  return sharedFile;
}

export const projectRepository = () =>
  new ProjectRepository(resolveSharedProjectsRegistryPath(dataRoot, app.getPath('userData')));

/** Capture only the current conversation's right-side Viewer for visual checks. */
