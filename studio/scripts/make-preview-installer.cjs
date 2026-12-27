// Independent installer identity: does not replace the full product installation.
const fs=require('node:fs'), path=require('node:path'), crypto=require('node:crypto');
const {execFileSync}=require('node:child_process');
const source=path.resolve(__dirname,'..');
const key=crypto.createHash('sha256').update(source).digest('hex').slice(0,16);
const root=path.join(process.env.LOCALAPPDATA,'Tianix','installer-links',key);
fs.mkdirSync(path.dirname(root),{recursive:true});
if(!fs.existsSync(root))fs.symlinkSync(source,root,'junction');
if(fs.realpathSync(root).toLowerCase()!==fs.realpathSync(source).toLowerCase())throw new Error('Installer link mismatch');
// NuGet's legacy path handling counts the source prefix toward MAX_PATH.
// Alias the package itself so deep dependency paths fit within MAX_PATH.
const appSource=path.join(source,'dist/preview/PartiCraft-Preview-win32-x64');
// NuGet's old ZIP writer repeatedly rewrites large packages. Ask it only for
// standards-compliant metadata (including every extensionless part), then use
// the maintained 7-Zip refresh/audit path to compress the real payload once.
const metadataSource=path.join(source,'.local/build/preview-installer-metadata-'+Date.now());
fs.mkdirSync(metadataSource,{recursive:true});
fs.mkdirSync(path.join(metadataSource,'locales'));
fs.mkdirSync(path.join(metadataSource,'resources'));
const seen=new Set();
const walk=dir=>{for(const entry of fs.readdirSync(dir,{withFileTypes:true})){
  const file=path.join(dir,entry.name);if(entry.isDirectory())walk(file);else{
    const relative=path.relative(appSource,file),extension=path.extname(file).toLowerCase();
    if(!extension||!seen.has(extension)||relative==='PartiCraft.exe'){
      const target=path.join(metadataSource,relative);fs.mkdirSync(path.dirname(target),{recursive:true});fs.writeFileSync(target,'');seen.add(extension);
    }
  }
}};walk(appSource);
const appAlias=path.join(require('node:os').tmpdir(),'pcm-'+Date.now().toString(36));
if(!fs.existsSync(appAlias))fs.symlinkSync(metadataSource,appAlias,'junction');
if(fs.realpathSync(appAlias).toLowerCase()!==fs.realpathSync(metadataSource).toLowerCase())throw new Error('Installer application link mismatch');
const vendor=path.join(root,'.local/installer-vendor');
fs.cpSync(path.join(root,'node_modules/electron-winstaller/vendor'),vendor,{recursive:true});
fs.copyFileSync(path.join(vendor,'7z-x64.exe'),path.join(vendor,'7z.exe'));
fs.copyFileSync(path.join(vendor,'7z-x64.dll'),path.join(vendor,'7z.dll'));
// A small valid PE is sufficient for metadata generation. It is never run or
// delivered: refresh-installer requires the complete real payload to match.
fs.copyFileSync(path.join(vendor,'Squirrel.exe'),path.join(metadataSource,'PartiCraft.exe'));
fs.copyFileSync(path.join(vendor,'Squirrel.exe'),path.join(appSource,'squirrel.exe'));
const upper=fs.readdirSync(appSource).find(name=>name.toLowerCase()==='squirrel.exe');
if(upper!=='squirrel.exe'){
  fs.renameSync(path.join(appSource,upper),path.join(appSource,'squirrel-case.tmp'));
  fs.renameSync(path.join(appSource,'squirrel-case.tmp'),path.join(appSource,'squirrel.exe'));
}
(async()=>{
  await require('electron-winstaller').createWindowsInstaller({
    appDirectory:appAlias,
    outputDirectory:path.join(root,'dist/preview/installer'),
    name:'PartiCraftPreview',title:'PartiCraft Preview',authors:'PartiCraft',owners:'PartiCraft',version:'0.1.0',
    description:'PartiCraft pre/post-processing edition with geometry, meshes and particles. No numerical solver included.',
    exe:'PartiCraft.exe',setupExe:'PartiCraft-Preview-0.1.0-Setup.exe',
    setupIcon:path.join(root,'assets/branding/particraft.ico'),loadingGif:path.join(root,'assets/branding/setup.gif'),
    noMsi:true,noDelta:true,remoteReleases:undefined,iconUrl:'',vendorDirectory:vendor,
    usePackageJson:false,skipUpdateIcon:true,
    nuspecTemplate:path.join(root,'packaging/windows/Tianix.nuspectemplate'),
  });
  execFileSync(path.join(root,'.local/runtime/python/python.exe'),['-I','-X','utf8',path.join(root,'scripts/refresh-installer.py'),'--preview'],
    {windowsHide:true,stdio:'inherit'});
})().catch(error=>{console.error(error);process.exitCode=1});
