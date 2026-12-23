import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {control} from './control.mjs';
import supervisor from './supervisor.ts';
const dir=mkdtempSync(join(tmpdir(),'foundry-guard-'));
const lead=control(dir,'orchestrator'),worker=control(dir,'fixer');
test('only lead can hold, never release an active worker',()=>{
 assert.throws(()=>worker.command('hold','builder'));
 assert.throws(()=>lead.command('hold','orchestrator'));
 worker.mark('tool:bash');assert.equal(lead.command('hold','fixer').state,'tool:bash');
 assert.throws(()=>lead.command('release','fixer'));
 worker.mark('idle');assert.equal(lead.command('release','fixer').held,false);
});
test('hold prevents late work, settlement ends further tools, finished lead cannot reopen',()=>{
 process.env.FOUNDRY_CONTROL=dir;process.env.FOUNDRY_SEAT='fixer';
 const h={};supervisor({on:(name,fn)=>h[name]=fn});
 const bash=command=>h.tool_call({toolName:'bash',input:{command},toolCallId:'t'});
 h.agent_start();assert.equal(bash('true').terminate,true);assert.equal(bash('git status'),undefined);
 h.tool_result({toolName:'jam_no_reply',toolCallId:'t',content:[{type:'text',text:'{"status":"settled"}'}]});
 assert.equal(bash('git status').terminate,true);h.agent_settled({});
 lead.command('hold','fixer');h.agent_start();assert.equal(bash('git status').block,true);h.agent_settled({});
 assert.equal(lead.snapshot().find(x=>x.seat==='fixer').state,'held');
 lead.command('finish');assert.throws(()=>lead.command('release','fixer'));
});
