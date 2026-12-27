// Filesystem-only packaging regression: no application/service/model is run.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const os = require("node:os");
const root = path.resolve(__dirname, "../..");
const config = require("../../apps/studio/forge.config.ts");

test("package retains immutable MPM bundle and removes only development install", async () => {
  const stage = await fs.mkdtemp(
    path.join(os.tmpdir(), "particraft-package-audit-"),
  );
  try {
    const runtime = path.join(stage, "resources/runtime");
    await fs.mkdir(path.join(runtime, "solvers/mpm-2.0.0"), {
      recursive: true,
    });
    await fs.mkdir(path.join(runtime, "solver-bundles/mpm-2.0.0"), {
      recursive: true,
    });
    await fs.writeFile(
      path.join(runtime, "solvers/mpm-2.0.0/installation.json"),
      "old absolute paths",
    );
    await fs.writeFile(
      path.join(runtime, "solver-bundles/mpm-2.0.0/manifest.keep"),
      "immutable delivery",
    );
    await config.packagerConfig.afterCopyExtraResources[0](stage);
    assert.ok(!(await fs.readdir(runtime)).includes("solvers"));
    assert.equal(
      await fs.readFile(
        path.join(runtime, "solver-bundles/mpm-2.0.0/manifest.keep"),
        "utf8",
      ),
      "immutable delivery",
    );
    assert.ok(
      config.packagerConfig.extraResource.includes(
        path.join(root, ".local/runtime"),
      ),
    );
  } finally {
    assert.ok(stage.startsWith(path.resolve(os.tmpdir()) + path.sep));
    await fs.rm(stage, { recursive: true, force: true });
  }
});

test("package cleanup refuses a runtime junction outside its staging directory", async () => {
  const stage = await fs.mkdtemp(
    path.join(os.tmpdir(), "particraft-package-guard-"),
  );
  const original = await fs.mkdtemp(
    path.join(os.tmpdir(), "particraft-package-original-"),
  );
  try {
    await fs.mkdir(path.join(stage, "resources"), { recursive: true });
    await fs.mkdir(path.join(original, "solvers"));
    await fs.writeFile(path.join(original, "solvers/keep"), "must survive");
    await fs.symlink(
      original,
      path.join(stage, "resources/runtime"),
      "junction",
    );
    await assert.rejects(
      config.packagerConfig.afterCopyExtraResources[0](stage),
      /Invalid staged/,
    );
    assert.equal(
      await fs.readFile(path.join(original, "solvers/keep"), "utf8"),
      "must survive",
    );
  } finally {
    assert.ok(stage.startsWith(path.resolve(os.tmpdir()) + path.sep));
    assert.ok(original.startsWith(path.resolve(os.tmpdir()) + path.sep));
    await fs.rm(stage, { recursive: true, force: true });
    await fs.rm(original, { recursive: true, force: true });
  }
});

test("packager lifecycle callback is actually completed", async () => {
  const stage = await fs.mkdtemp(path.join(os.tmpdir(), "particraft-hook-callback-"));
  try {
    await fs.mkdir(path.join(stage, "resources/runtime"), {recursive:true});
    await new Promise((resolve,reject)=>config.packagerConfig.afterCopyExtraResources[0](
      stage,"42.3.3","win32","x64",error=>error?reject(error):resolve()));
  } finally {
    assert.ok(stage.startsWith(path.resolve(os.tmpdir()) + path.sep));
    await fs.rm(stage,{recursive:true,force:true});
  }
});

test("build and installer agree with the actual Forge executable while preserving update identity", async () => {
  const build = await fs.readFile(
    path.join(root, "scripts/build-windows.ps1"),
    "utf8",
  );
  const installer = await fs.readFile(
    path.join(root, "scripts/make-installer.cjs"),
    "utf8",
  );
  const manifest = await fs.readFile(
    path.join(root, "scripts/release-manifest.py"),
    "utf8",
  );
  const refresh = await fs.readFile(
    path.join(root, "scripts/refresh-installer.py"),
    "utf8",
  );
  assert.equal(config.packagerConfig.executableName, "PartiCraft");
  assert.match(build, /apps\\studio\\out\\PartiCraft-win32-x64/);
  assert.match(installer, /dist\/PartiCraft-win32-x64/);
  assert.match(installer, /exe:\s*['"]PartiCraft.exe['"]/);
  assert.match(installer, /name:\s*['"]Tianix['"]/);
  assert.match(manifest, /dist\/PartiCraft-win32-x64/);
  assert.match(manifest, /mpm-launcher\.py/);
  assert.match(manifest, /Retired shared MPM engine/);
  assert.match(refresh, /dist\/PartiCraft-win32-x64/);
  assert.match(refresh, /prefix\+'PartiCraft.exe'/);
});
