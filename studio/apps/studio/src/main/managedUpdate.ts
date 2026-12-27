import { spawn } from 'node:child_process';
import { once } from 'node:events';
import path from 'node:path';
import {
  type AssetRequest,
  atomicWrite,
  downloadComponent,
  metadata,
  verifyFile,
} from './updateDownload';
import { findInstall, planUpdate, VerificationError } from './updateManifest';

const MANIFEST = 'release-manifest.json';
const SIGNATURE = MANIFEST + '.sig';

export async function resolveUpdate(
  version: string,
  request: AssetRequest,
  install = findInstall()
) {
  if (!install?.active.public_key_ed25519_b64?.trim()) return;
  const raw = await metadata(request, MANIFEST, 256 * 1024);
  if (!raw?.length) throw new VerificationError(true);
  const signature = await metadata(request, SIGNATURE, 1024).catch(() => {
    throw new VerificationError();
  });
  if (!signature?.length) throw new VerificationError(true);
  const plan = planUpdate(install.active, version, raw, signature);
  const local = process.env.LOCALAPPDATA;
  if (!local || !path.isAbsolute(local)) throw new Error('Missing local application directory');
  const dir = path.join(local, 'PartiCraft', 'updates', version);
  const files = plan.files.map((component) => path.join(dir, component.name));

  async function prepare(progress: (percent: number) => void) {
    assertInstallUnchanged();
    let done = 0;
    let last = -1;
    for (const component of plan.files) {
      await downloadComponent(dir, component, request, (bytes) => {
        const percent = Math.floor((100 * (done + bytes)) / plan.size);
        if (percent === last) return;
        last = percent;
        progress(percent);
      });
      done += component.size;
    }
  }

  function assertInstallUnchanged() {
    const current = findInstall();
    if (
      current?.root !== install?.root ||
      JSON.stringify(current?.active) !== JSON.stringify(install?.active)
    )
      throw new VerificationError();
  }

  async function revalidate() {
    for (const [index, file] of files.entries()) await verifyFile(file, plan.files[index]);
    assertInstallUnchanged();
  }

  const handoff = async () => {
    if (plan.layer === 'full') throw new VerificationError();
    await revalidate();
    const manifestPath = path.join(dir, MANIFEST);
    const sigPath = path.join(dir, SIGNATURE);
    const planPath = path.join(dir, 'update-plan.json');
    atomicWrite(manifestPath, raw);
    atomicWrite(sigPath, signature);
    atomicWrite(
      planPath,
      JSON.stringify({
        target_version: version,
        manifest_path: manifestPath,
        sig_path: sigPath,
        open_zip: plan.layer === 'L2' ? '' : files[0],
        solver_zip: plan.layer === 'L2' ? files[0] : files[1] ?? '',
      })
    );
    const child = spawn(
      install.helper,
      [
        '--install-root',
        install.root,
        '--plan',
        planPath,
        '--wait-pid',
        String(process.pid),
        '--relaunch',
      ],
      { detached: true, stdio: 'ignore', windowsHide: true }
    );
    await once(child, 'spawn');
    child.unref();
  };

  return {
    version,
    layer: plan.layer,
    size: plan.size,
    prepare,
    assertInstallUnchanged,
    revalidate,
    handoff,
    installer: plan.layer === 'full' ? files[0] : undefined,
  };
}
