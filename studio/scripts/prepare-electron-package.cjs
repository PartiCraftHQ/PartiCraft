// Restore the exact packaging archive, checked against the pinned npm release.
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const root=path.resolve(__dirname,'..');
const version=require('../node_modules/electron/package.json').version;
const checksums=require('../node_modules/electron/checksums.json');
const name=`electron-v${version}-win32-x64.zip`,target=path.join(root,'.local/downloads',name);
const digest=file=>crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
(async()=>{
  if(!fs.existsSync(target)){
    const source=await require('@electron/get').downloadArtifact({version,artifactName:'electron',platform:'win32',arch:'x64',checksums});
    if(digest(source)!==checksums[name])throw new Error('Pinned Electron checksum mismatch');
    fs.mkdirSync(path.dirname(target),{recursive:true});fs.copyFileSync(source,target);
  }
  if(digest(target)!==checksums[name])throw new Error('Packaging archive checksum mismatch');
  console.log(`Verified ${name}`);
})().catch(e=>{console.error(e.message);process.exitCode=1});
