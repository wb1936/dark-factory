// Dedicated BAND entrypoint: node launch.mjs <seat> <absolute fresh root> [init]
import {isAbsolute,join,resolve} from 'node:path';
const [name,root,mode='acp']=process.argv.slice(2);
if (!root || !isAbsolute(root) || !['init','acp'].includes(mode) || !/^E:\\(?:FoundryRunV10|FoundryLab\\cache\\v10-[a-z0-9-]+)$/i.test(resolve(root))) throw Error('Expected seat, separate absolute root, and optional init');
process.env.FOUNDRY_CONFIG=join(import.meta.dirname,'factory.json');
const {profile,prepare,antigravityToken,serveProfile}=await import('file:///E:/FoundryLab/runtime/seat.mjs');
const p=profile(name,resolve(root));
// Use existing dependencies only. No installation, linking or inherited session data.
p.env.PATH='E:/FoundryRunV7/venv/Scripts;'+p.env.PATH;
p.env.PLAYWRIGHT_BROWSERS_PATH='E:/FoundryRunV7/ms-playwright';
p.env.PYTHONDONTWRITEBYTECODE='1';
p.env.npm_config_offline='true';
p.env.PIP_NO_INDEX='1';
p.env.FOUNDRY_SEAT=name;
p.env.FOUNDRY_CONTROL=join(p.work,'supervision');
await prepare(p);
if(mode==='acp') {antigravityToken(p);await serveProfile(p);}
else console.log(name,p.chain[0],p.effort);
