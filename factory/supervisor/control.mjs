// V10 seat-local controls only. No BAND credentials, process control, messages or shell execution.
import {existsSync,readFileSync,writeFileSync,mkdirSync,renameSync,appendFileSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
export const roles=['orchestrator','builder','reviewer','researcher','fixer','comms','scout1','scout2','scout3','scout4'];
export function control(dir,seat){
 if(!roles.includes(seat)||!dir)throw Error('Unknown seat');
 mkdirSync(dir,{recursive:true});
 const path=k=>join(dir,k+'.json');
 function read(k){return existsSync(path(k))?JSON.parse(readFileSync(path(k),'utf8')):null}
 function write(k,v){const tmp=path(k)+'.'+process.pid+'.tmp';writeFileSync(tmp,JSON.stringify(v));renameSync(tmp,path(k))}
 function log(event,detail){appendFileSync(join(dir,seat+'.jsonl'),JSON.stringify({at:new Date(),event,detail})+'\n')}
 const held=r=>!!read(r+'-hold')?.held;
 const closed=()=>!!read('closed');
 function snapshot(){return roles.map(r=>{const s=read(r);return {seat:r,held:held(r),state:s?.state??'unstarted',ageSeconds:s?Math.floor((Date.now()-s.at)/1000):null}})}
 function command(op,target){
  if(op==='status')return snapshot();
  if(seat!=='orchestrator'||closed())throw Error('Lead only; no changes after close');
  if(op==='finish'){write('closed',{at:Date.now()});log(op);return 'Health timer closed'}
  if(!['hold','release'].includes(op)||!roles.includes(target)||target===seat)throw Error('Invalid operation or target');
  const s=read(target);if(op==='release'&&(!s||!['idle','held'].includes(s.state)))throw Error('Cannot release active or unknown worker');
  write(target+'-hold',{held:op==='hold',at:Date.now()});log(op,target);return snapshot().find(x=>x.seat===target)
 }
 return {held,closed,snapshot,command,log,mark:state=>write(seat,{at:Date.now(),state})};
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url))console.log(JSON.stringify(control(process.env.FOUNDRY_CONTROL,process.env.FOUNDRY_SEAT).command(...process.argv.slice(2))));
