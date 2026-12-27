import fs from 'node:fs';
import path from 'node:path';
import { app } from 'electron';

export type HostModulePackage = 'cad-runtime' | 'solver-mcp' | 'particraft-agent';

const PACKAGE_RELATIVE_DIRS: Record<HostModulePackage, readonly string[]> = {
  'cad-runtime': ['packages', 'cad-runtime', 'src'],
  'solver-mcp': ['packages', 'solver-mcp', 'src'],
  'particraft-agent': ['services', 'particraft-agent', 'src'],
};

// Shared developer runtimes may predate the checked-out host contract.
export function hostModule(pkg: HostModulePackage, module: string) {
  const flags = ['-I', '-B', '-X', 'utf8'];
  if (app?.isPackaged !== false || typeof app.getAppPath !== 'function') {
    return [...flags, '-m', module];
  }
  const source = path.resolve(app.getAppPath(), '../..', ...PACKAGE_RELATIVE_DIRS[pkg]);
  if (!fs.existsSync(source)) {
    return [...flags, '-m', module];
  }
  return [
    ...flags,
    '-c',
    "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module(sys.argv.pop(1),run_name='__main__',alter_sys=True)",
    source,
    module,
  ];
}
