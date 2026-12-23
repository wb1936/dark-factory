import {spawn} from 'node:child_process';
import {Readable,Writable} from 'node:stream';
import {readFileSync,mkdtempSync,globSync} from 'node:fs';
import {resolve} from 'node:path';
import {client,methods,PROTOCOL_VERSION,ndJsonStream} from 'file:///E:/FoundryLab/runtime/node_modules/@agentclientprotocol/sdk/dist/acp.js';
process.chdir(import.meta.dirname);
const root=mkdtempSync('E:/FoundryLab/cache/v10-probe-'), seats=JSON.parse(readFileSync('factory.json')).seats;
async function test(n){const p=spawn(process.execPath,[resolve('launch.mjs'),n,root],{stdio:['pipe','pipe','pipe']});let text='',err='';p.stderr.on('data',b=>err+=b);const timeout=setTimeout(()=>p.kill(),100000);try{await client({name:'readiness'}).connectWith(ndJsonStream(Writable.toWeb(p.stdin),Readable.toWeb(p.stdout)),async ctx=>{
ctx.onNotification?.(methods.client.session.update,x=>{if(x.update?.sessionUpdate==='agent_message_chunk')text+=x.update.content?.text??''});
await ctx.request(methods.agent.initialize,{protocolVersion:PROTOCOL_VERSION,clientCapabilities:{}});
const s=await ctx.request(methods.agent.session.new,{cwd:resolve(root,'work'),mcpServers:[]});
const val=id=>s.configOptions?.find(x=>x.id===id)?.currentValue;
console.log(n,val('model'),val('thinking'));if(val('model')!==seats[n].chain[0]||val('thinking')!==seats[n].effort)throw Error('route mismatch');
const r=await ctx.request(methods.agent.session.prompt,{sessionId:s.sessionId,prompt:[{type:'text',text:'Readiness test only, not an assignment. Without tools reply only PONG.'}]});
const msgs=globSync('**/*.jsonl',{cwd:resolve(root,'profiles',n,'.pi/agent/sessions')}).flatMap(f=>readFileSync(resolve(root,'profiles',n,'.pi/agent/sessions',f),'utf8').trim().split('\n').map(JSON.parse)).map(x=>x.message).filter(x=>x?.role==='assistant');const m=msgs.at(-1);if(m?.stopReason!=='stop'||!m.content.some(t=>t.text?.trim()==='PONG')||`${m.provider}/${m.model}`!==seats[n].chain[0])throw Error('unexpected reply '+m?.stopReason);console.log(n,r.stopReason,'PONG');
})}catch(e){console.log(n,'failed',String(e).replace(/[^\s]{38,}/g,'[omitted]').slice(0,235),err.match(/(?:cannot find (?:module|package)|not found|unavailable|invalid|quota|balance|unsupported|error loading|failed to load)[^\r\n]{0,92}/ig)?.slice(-2));process.exitCode=1}finally{clearTimeout(timeout);p.kill()}}
const names=process.argv.slice(2);console.log(root);while(names.length)await Promise.all(names.splice(0,3).map(test));
