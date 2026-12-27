// Use the already pinned Windows installer toolchain. No downloads or global
// compiler installation during packaging, and no upstream update endpoint.
const path = require("node:path");
const fs = require("node:fs");
const crypto = require("node:crypto");
const sourceRoot = path.resolve(__dirname, "..");
// Squirrel's legacy resource editor cannot load Unicode file paths.
const key = crypto
  .createHash("sha256")
  .update(sourceRoot)
  .digest("hex")
  .slice(0, 16);
const root = path.join(
  process.env.LOCALAPPDATA,
  "Tianix",
  "installer-links",
  key,
);
fs.mkdirSync(path.dirname(root), { recursive: true });
if (!fs.existsSync(root)) fs.symlinkSync(sourceRoot, root, "junction");
if (
  fs.realpathSync(root).toLowerCase() !==
  fs.realpathSync(sourceRoot).toLowerCase()
)
  throw new Error("Installer junction target mismatch");
const vendor = path.join(root, ".local/installer-vendor");
fs.cpSync(path.join(root, "node_modules/electron-winstaller/vendor"), vendor, {
  recursive: true,
});
// This pinned Squirrel binary looks for 7z.exe; the npm package ships the
// architecture-suffixed tool. Stage aliases without modifying node_modules.
fs.copyFileSync(path.join(vendor, "7z-x64.exe"), path.join(vendor, "7z.exe"));
fs.copyFileSync(path.join(vendor, "7z-x64.dll"), path.join(vendor, "7z.dll"));
async function make() {
  if (process.argv.includes("--embed-only")) {
    embed();
    return;
  }
  if (process.argv.includes("--resume")) {
    // Resume only an explicitly requested completed NuGet archive from this build.
    const completed = path.join(root, "dist/installer/Tianix.0.1.0.nupkg");
    if (!fs.existsSync(completed))
      throw new Error("No completed installer input to resume");
    const archive = path.join(
      root,
      ".local/installer-input/Tianix.0.1.0.nupkg",
    );
    fs.mkdirSync(path.dirname(archive), { recursive: true });
    fs.copyFileSync(completed, archive);
    await new Promise((resolve, reject) => {
      const child = require("node:child_process").spawn(
        path.join(vendor, "Squirrel.exe"),
        [
          "--releasify",
          archive,
          "--releaseDir",
          path.join(root, "dist/installer"),
          "--loadingGif",
          path.join(root, "assets/branding/setup.gif"),
          "--setupIcon",
          path.join(root, "assets/branding/particraft.ico"),
          "--no-msi",
          "--no-delta",
        ],
        { windowsHide: true, stdio: "inherit" },
      );
      child.on("error", reject);
      child.on("exit", (code) =>
        code === 0 ? resolve() : reject(new Error(`Releasify failed: ${code}`)),
      );
    });
    fs.renameSync(
      path.join(root, "dist/installer/Setup.exe"),
      path.join(root, "dist/installer/Tianix-0.1.0-Setup.exe"),
    );
    embed();
    return;
  }
  await require("electron-winstaller").createWindowsInstaller({
    appDirectory: path.join(root, "dist/PartiCraft-win32-x64"),
    outputDirectory: path.join(root, "dist/installer"),
    name: "Tianix",
    title: "PartiCraft",
    authors: "PartiCraft",
    owners: "PartiCraft",
    version: "0.1.0",
    description: "PartiCraft AI simulation studio",
    exe: "PartiCraft.exe",
    setupExe: "Tianix-0.1.0-Setup.exe",
    setupIcon: path.join(root, "assets/branding/particraft.ico"),
    loadingGif: path.join(root, "assets/branding/setup.gif"),
    noMsi: true,
    noDelta: true,
    remoteReleases: undefined,
    iconUrl: "",
    vendorDirectory: vendor,
    nuspecTemplate: path.join(root, "packaging/windows/Tianix.nuspectemplate"),
  });
  embed();
}
function embed() {
  require("node:child_process").execFileSync(
    path.join(root, ".local/runtime/python/python.exe"),
    ["-I", path.join(root, "scripts/embed-installer.py")],
    { windowsHide: true, stdio: "inherit", timeout: 240000 },
  );
}
make().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
