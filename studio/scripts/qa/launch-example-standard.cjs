/* Run the actual product with its normal persistent profile, not a QA clone. */
const fs=require('node:fs'),path=require('node:path'),cp=require('node:child_process');
const repo=path.resolve(__dirname,'../..');
const env={...process.env,ENABLE_PLAYWRIGHT:'1',PLAYWRIGHT_DEBUG_PORT:'9324'};
for(const key of ['TIANIX_DATA_DIR','TIANIX_PROJECTS_DIR','TIANIX_SOLVER_URL','TIANIX_SOLVER_KEY','TIANIX_DEBUG_DESKTOP','PARTICRAFT_PATH_ROOT']) delete env[key];
for(const name of ['.env','.local/data/credentials.env']){const p=path.join(repo,name);if(fs.existsSync(p))Object.assign(env,require('dotenv').parse(fs.readFileSync(p)));}
const logs=path.join(repo,'artifacts/example-grasp');
const out=fs.openSync(path.join(logs,'standard.stdout.log'),'a'),err=fs.openSync(path.join(logs,'standard.stderr.log'),'a');
const child=cp.spawn(path.join(repo,'node_modules/electron/dist/electron.exe'),['.'],{cwd:path.join(repo,'apps/studio'),env,windowsHide:false,detached:true,stdio:['ignore',out,err]});child.unref();fs.closeSync(out);fs.closeSync(err);
const record={at:new Date().toISOString(),pid:child.pid,cdp:'http://127.0.0.1:9324',profile:path.join(repo,'.local/data'),normalProductBuild:true};fs.writeFileSync(path.join(logs,'standard-launch.json'),JSON.stringify(record,null,2));console.log(record);
