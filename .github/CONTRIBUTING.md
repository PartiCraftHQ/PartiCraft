# Contributing to PartiCraft Studio

This repository contains the PartiCraft desktop client, ACP agent, CAD and meshing runtimes, MCP and SDK packages, and public contracts, with contributions licensed under [Apache-2.0](../LICENSE).

## 1. Local Setup

Run this command from the `studio/` workspace directory to set up managed Node.js, pnpm, and Python dependencies in `.local/`.

```powershell
cd studio
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/bootstrap.ps1 -PreprocessingOnly
```

## 2. Verification

| Check | Command |
| --- | --- |
| TypeScript | `.\.local\tools\node\node.exe node_modules\typescript\bin\tsc --noEmit -p apps\studio\tsconfig.json` |
| i18n (16 locales) | `.\.local\tools\node\node.exe apps\studio\scripts\i18n-check.js` and `.\.local\tools\node\node.exe apps\studio\scripts\i18n-validate-locale.js` |
| Desktop unit tests (Vitest) | `.\.local\tools\node\node.exe node_modules\vitest\vitest.mjs run --root apps/studio` |
| Host & API tests (pytest) | `python -m pytest -c services/compute-service/pytest.ini --import-mode=importlib packages/solver-mcp/tests packages/preprocessing/tests services/particraft-agent/tests services/compute-service/tests products/solver/tests/api scripts/tests -q` |
| Host contract sync | `.\.local\tools\node\node.exe contracts\host_public\check-host-contract.cjs` |

End-to-end solver runs optionally accept `PARTICRAFT_UNIFIED_SOLVER_ENTRY` or `TIANIX_SOLVER_URL`.

## 3. Pull Requests

1. Solver integration uses `contracts/solver_public`, CLI, `/solver/v1`, or MCP interfaces.
2. Schema updates under `contracts/host_public/` must regenerate TypeScript/Python bindings and pass `check-host-contract.cjs`.
3. User-facing UI text changes must update all 16 locale catalogs and pass `i18n-check.js` and `i18n-validate-locale.js`.
4. Add or update focused unit tests for behavioral changes.
