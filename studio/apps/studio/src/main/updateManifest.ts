import { createPublicKey, verify } from 'node:crypto';
import { existsSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { isNewerRelease, releaseVersion } from '../utils/appUpdates';

export class VerificationError extends Error {
  constructor(readonly missingManifest = false) {
    super(missingManifest ? 'Signed update manifest missing' : 'Update verification failed');
  }
}

export interface ActiveInstall {
  schema: number;
  install_id: string;
  active_slot: string;
  state: string;
  version: string;
  base_id: string;
  solver_abi_hash: string;
  solver_build_id: string;
  open_tree_hash: string;
  public_key_ed25519_b64?: string;
}

export type Component = { name: string; size: number; sha256: string };
type Manifest = {
  schema: number;
  product: string;
  channel: string;
  platform: string;
  repo: string;
  tag: string;
  version: string;
  min_base_version: string;
  allowed_base_ids: string[];
  required_solver_abi_hash: string;
  solver_build_id: string;
  open_tree_hash: string;
  components: Partial<Record<'open' | 'solver' | 'full', Component>>;
};

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim();
}

export function findInstall(start = path.dirname(process.execPath)) {
  const override = process.env.PARTICRAFT_INSTALL_ROOT;
  for (let root = path.resolve(override || start); ; root = path.dirname(root)) {
    const file = path.join(root, 'active.json');
    const helper = path.join(root, 'updater-helper.exe');
    if (existsSync(file)) {
      const active: ActiveInstall = JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
      if (
        !existsSync(helper) ||
        !statSync(helper).isFile() ||
        active.schema !== 1 ||
        ![
          active.install_id,
          active.active_slot,
          active.base_id,
          active.solver_abi_hash,
          active.solver_build_id,
          active.open_tree_hash,
        ].every(nonempty) ||
        !releaseVersion(active.version) ||
        active.state !== 'committed' ||
        (active.public_key_ed25519_b64 !== undefined &&
          typeof active.public_key_ed25519_b64 !== 'string')
      ) {
        throw new VerificationError();
      }
      if (active.public_key_ed25519_b64?.trim()) {
        active.public_key_ed25519_b64 = rawPublicKey(active.public_key_ed25519_b64).toString(
          'base64'
        );
      }
      return { root, helper, active };
    }
    if (override || path.dirname(root) === root) return null;
  }
}

function decode(value: string) {
  const bytes = Buffer.from(value.trim(), 'base64');
  if (bytes.toString('base64') !== value.trim()) throw new VerificationError();
  return bytes;
}

const ed25519SpkiPrefix = Buffer.from('302a300506032b6570032100', 'hex');

function rawPublicKey(encoded: string) {
  const bytes = decode(encoded);
  if (bytes.length === 32) return bytes;
  if (
    bytes.length !== ed25519SpkiPrefix.length + 32 ||
    !bytes.subarray(0, ed25519SpkiPrefix.length).equals(ed25519SpkiPrefix)
  )
    throw new VerificationError();
  return bytes.subarray(ed25519SpkiPrefix.length);
}

export function planUpdate(
  active: ActiveInstall,
  version: string,
  raw: Buffer,
  signature?: Buffer
) {
  try {
    const key = active.public_key_ed25519_b64;
    if (!key || !signature) throw new VerificationError();
    const publicKey = createPublicKey({
      key: Buffer.concat([ed25519SpkiPrefix, rawPublicKey(key)]),
      format: 'der',
      type: 'spki',
    });
    const sig = decode(signature.toString('utf8'));
    if (sig.length !== 64 || !verify(null, raw, publicKey, sig)) throw new VerificationError();

    const manifest: Manifest = JSON.parse(raw.toString('utf8').replace(/^\uFEFF/, ''));
    if (
      manifest.schema !== 1 ||
      manifest.product !== 'PartiCraft' ||
      manifest.channel !== 'stable' ||
      manifest.platform !== 'win32-x64' ||
      manifest.repo !== 'PartiCraftHQ/PartiCraft' ||
      manifest.version !== version ||
      releaseVersion(manifest.tag) !== version ||
      !isNewerRelease(version, active.version) ||
      !releaseVersion(manifest.min_base_version) ||
      !Array.isArray(manifest.allowed_base_ids) ||
      !manifest.allowed_base_ids.every(nonempty) ||
      ![manifest.required_solver_abi_hash, manifest.solver_build_id, manifest.open_tree_hash].every(
        nonempty
      )
    ) {
      throw new VerificationError();
    }
    const { open, solver, full } = manifest.components;
    const compatible =
      manifest.allowed_base_ids.includes(active.base_id) &&
      !isNewerRelease(manifest.min_base_version, active.version);
    const sameSolver =
      active.solver_abi_hash === manifest.required_solver_abi_hash &&
      active.solver_build_id === manifest.solver_build_id;
    const sameOpen = active.open_tree_hash === manifest.open_tree_hash;
    function selectComponents() {
      if (compatible && sameSolver && open) return { layer: 'L1' as const, files: [open] };
      if (compatible && sameOpen && !sameSolver && solver)
        return { layer: 'L2' as const, files: [solver] };
      if (compatible && open && solver) return { layer: 'L1+L2' as const, files: [open, solver] };
      if (full) return { layer: 'full' as const, files: [full] };
      throw new VerificationError();
    }
    const { layer, files } = selectComponents();
    const names = new Set<string>();
    for (const file of files) {
      const name = file.name;
      if (
        !nonempty(name) ||
        !/^[A-Za-z0-9_-][A-Za-z0-9._-]{0,175}$/.test(name) ||
        name.includes('..') ||
        /^(con|prn|aux|nul|com\d|lpt\d)\./i.test(name) ||
        names.has(name.toLowerCase()) ||
        !(file === full ? /Setup\.exe$/i : /\.zip$/i).test(name) ||
        !Number.isSafeInteger(file.size) ||
        file.size <= 0 ||
        file.size > 1024 ** 3 ||
        !nonempty(file.sha256) ||
        !/^[a-f0-9]{64}$/i.test(file.sha256)
      ) {
        throw new VerificationError();
      }
      names.add(name.toLowerCase());
    }
    return { layer, files, size: files.reduce((sum, file) => sum + file.size, 0) } as const;
  } catch {
    throw new VerificationError();
  }
}
