/* Landscape print regression on one simulated browser-local Shift draft.
 * The print button must render exactly the previously saved Gantt data.
 */
const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const markup=fs.readFileSync(process.argv[2],'utf8');
assert(markup.includes('@page{size:letter landscape;margin:7mm}'));
assert(markup.includes('.day:last-child{page-break-after:auto'));
assert(markup.includes('onclick="window.print()"'));
assert(markup.includes('Anteprima / Stampa PDF'));
assert(markup.includes('-webkit-print-color-adjust:exact'));
const seed={
  site:'WP',account:77,area:'FOH',start:'2027-01-01',
  roster:[{id:432,name:'Example Server',role:'Server',grade:'Server',initials:'ES',seniority:'2026-06-01'}],
  unmapped_count:0,
  windows:Array.from({length:7},()=>({start:20,end:48,configured:false,closed:false,provisional:true})),
  f:Array.from({length:7},()=>Array.from({length:48},()=>[50,10]))
};
const sites=[{code:'WP',name:'Winter Park',areas:['FOH']}];
const weekly=Array.from({length:7},(_,day)=>day===0?[[24,32]]:[]);
const localDraft=JSON.stringify({ids:[432],shifts:[weekly]});
const key='rfshift-areas-v1:77:WP:FOH:2027-01-01';
const outputs={};
let printed=0;
const context={
  document:{getElementById(id){return outputs[id]||(outputs[id]={textContent:'',value:'',innerHTML:''});}},
  localStorage:{getItem(id){return id===key?localDraft:null;},setItem(){}},
  window:{print(){printed++;}},
  alert(){},
  location:{href:''},
  Date,console
};
const body=markup.split('<script>')[1].split('</script>')[0]
  .replace('SHIFT_JSON',JSON.stringify(seed))
  .replace('ALLOWED_SITES_JSON',JSON.stringify(sites));
vm.runInNewContext(body,context);
assert(outputs.days.innerHTML.includes('Example Server'));
assert(outputs.days.innerHTML.includes('ES</td>'));
assert(outputs.days.innerHTML.includes('12:00'));
assert(outputs.days.innerHTML.includes('16:00'));
vm.runInNewContext('window.print()',context);
assert.strictEqual(printed,1);
console.log('SHIFT_LANDSCAPE_PRINT_FROM_LOCALSTORAGE_PASS');
