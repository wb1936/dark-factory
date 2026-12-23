// Disclosed, deterministic Pi lifecycle extension. No room messages or task text.
import {control} from './control.mjs';
export default function supervisor(pi:any){
 const seat=process.env.FOUNDRY_SEAT, c=control(process.env.FOUNDRY_CONTROL,seat);
 let busy=false,settled=false,active=false,last=0,tools=new Set<string>(),idleSince=0,ticks=0,aborting=false;
 const mark=(s:string)=>{last=Date.now();c.mark(s)};
 pi.on('session_start',()=>{mark('ready');c.log('ready',seat)});
 pi.on('agent_start',()=>{active=busy=true;aborting=settled=false;tools.clear();mark('working')});
 pi.on('tool_call',(e:any)=>{
  const cmd=e.toolName==='bash'?String(e.input.command??'').trim():'';
  if(c.held(seat)||settled||/^(?:true|:|exit\s+0)\s*;?$/.test(cmd)){
   c.log('blocked',settled?'after-settlement':c.held(seat)?'held':'no-op');
   return {block:true,terminate:true,reason:'V10 lifecycle guard: held, already settled or empty action. End turn.'};
  }
  tools.add(e.toolCallId);mark('tool:'+e.toolName.split('__').at(-1));
 });
 pi.on('tool_result',(e:any)=>{
  tools.delete(e.toolCallId);
  if(e.toolName.endsWith('jam_no_reply')&&!e.isError&&e.content.some((v:any)=>v.type==='text'&&/"status"\s*:\s*"settled"/.test(v.text))){settled=true;c.log('settled')}
  mark(settled?'settling':'working');
 });
 pi.on('turn_end',(e:any)=>{if(e.message?.stopReason==='error')c.log('provider-error');else if(!settled)mark('working')});
 pi.on('agent_settled',(e:any)=>{busy=false;tools.clear();idleSince=Date.now();mark(c.held(seat)?'held':'idle');c.log('turn-finished',e.aborted)});
 pi.on('session_start',(_:any,ctx:any)=>{
  const timer=setInterval(()=>{
   if(!active||c.closed())return;
   const now=Date.now();
   if(busy){
    // Never abort an executing tool. Bound stalled provider waits between tool calls.
    if(!aborting&&!tools.size&&(c.held(seat)||now-last>(settled?45000:420000))){aborting=true;c.log('abort-wait');ctx.abort()}
    return;
   }
   if(c.held(seat)){if(c.snapshot().find(x=>x.seat===seat)?.state!=='held')mark('held');return}
   if(seat!=='orchestrator'||now-idleSince<150000||!ctx.isIdle()||ctx.hasPendingMessages()||ticks>=240)return;
   idleSince=now;ticks++;const state=c.snapshot();c.log('health-event',ticks);
   pi.sendMessage({customType:'foundry-health',display:true,content:JSON.stringify({at:new Date(),seats:state})},{triggerTurn:true});
  },5000);timer.unref();
  pi.on('session_shutdown',()=>{clearInterval(timer);active=false});
 });
}
