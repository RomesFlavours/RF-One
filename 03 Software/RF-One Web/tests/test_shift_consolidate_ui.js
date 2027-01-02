/* Shift central save and Consolidate smoke without a live account.

Tests normal client-side request form shape, version changes, and local draft
preservation. The server runs separate CSRF/permissions/database tests.
*/
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[2],'utf8');
const script=html.split('<script>')[1].split('</script>')[0];
const seed={site:'WP',account:71,area:'FOH',start:'2027-01-01',server_version:null,
 server_status:null,server_snapshot:null,
 roster:[{id:10,name:'Jane Server',initials:'JS',role:'Server',grade:'Server',rank:3}],
 windows:Array.from({length:7},()=>({start:20,end:48,provisional:true,closed:false})),
 f:Array.from({length:7},()=>Array.from({length:48},()=>[40,5]))};
const site=[{code:'WP',name:'Winter Park',areas:['FOH']}];
const state=new Map();
const key='rfshift-areas-v1:71:WP:FOH:2027-01-01';
state.set(key,JSON.stringify({ids:[10],shifts:[[[[24,38]],[],[],[],[],[],[]]]}));
const els={};
const requests=[];
let confirmed=0;
const ctx={
 document:{getElementById(id){
  return els[id]||(els[id]={textContent:'',innerHTML:'',value:'',disabled:false,style:{}});
 }},
 localStorage:{getItem(k){return state.get(k)||null},setItem(k,v){state.set(k,v)}},
 fetch:async(url,options)=>{
  assert.strictEqual(url,'/management/shift/schedule');
  assert.strictEqual(options.method,'POST');
  assert.strictEqual(options.credentials,'same-origin');
  const body=new URLSearchParams(options.body);
  requests.push(body);
  assert.strictEqual(body.get('site'),'WP');
  assert.strictEqual(body.get('area'),'FOH');
  assert.strictEqual(body.get('start'),'2027-01-01');
  assert(body.get('csrf_token'),'CSRF is required');
  const snap=JSON.parse(body.get('snapshot'));
  assert.deepStrictEqual(snap.ids,[10]);
  assert.deepStrictEqual(snap.shifts[0][0],[[24,38]]);
  const ver=requests.length;
  assert.strictEqual(body.get('expected_version'),ver===1?'':String(ver-1));
  return {ok:true,status:200,json:async()=>({
    version:ver,status:body.get('action')==='CONSOLIDATE'?'CONSOLIDATED':'DRAFT',
    message:'Saved in RF-One.'
  })};
 },
 window:{confirm(){confirmed++;return true}},
 URLSearchParams,JSON,Promise,Date,Math,Number,Set,Map,console,
 location:{href:''},alert(){throw Error('Unexpected alert')}
};
const prepared=script.replace('SHIFT_JSON',JSON.stringify(seed))
 .replace('ALLOWED_SITES_JSON',JSON.stringify(site))
 +'\n;globalThis.__shiftTest={saveDraftToRFOne,consolidateShift,shifts,seed,serverState:()=>({serverVersion,serverStatus})};';
vm.runInNewContext(prepared,ctx);
const api=ctx.__shiftTest;
assert.strictEqual(api.shifts[0][0][0][0],24,'Must load existing local draft without clearing it');
(async()=>{
 await api.saveDraftToRFOne();
 assert.strictEqual(requests.length,1);
 assert.strictEqual(requests[0].get('action'),'SAVE_DRAFT');
 assert.strictEqual(api.serverState().serverVersion,1);
 await api.consolidateShift();
 assert.strictEqual(confirmed,1);
 assert.strictEqual(requests.length,2);
 assert.strictEqual(requests[1].get('action'),'CONSOLIDATE');
 assert.strictEqual(api.serverState().serverStatus,'CONSOLIDATED');
 assert.strictEqual(api.serverState().serverVersion,2);
 assert(state.get(key).includes('"ids":[10]'),'Local recovery draft must remain');
 assert(els.message.textContent.includes('Version 2'));
 console.log('SHIFT_CONSOLIDATE_CENTRAL_UI_PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
