/* One-page Letter landscape regression from a real localStorage-shaped draft.
 * Seven weekdays must be in ONE matrix, rather than 7 print sheets.
 */
const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const markup=fs.readFileSync(process.argv[2],'utf8');
assert(markup.includes('@page{size:letter landscape;margin:5mm}'));
assert(markup.includes('onclick="printShiftOnePage()"'));
assert(markup.includes('tr.p-employee'));
assert(markup.includes('id="printSheet"'));
assert(!markup.includes('page-break-after:always'));
const seed={
 site:'MD',account:77,area:'FOH',start:'2027-01-01',
 roster:[
  {id:432,name:'Example Server',role:'Server',grade:'Server',initials:'ES',seniority:'2026-06-01'},
  {id:433,name:'Example Host',role:'Host',grade:'Host',initials:'EH',seniority:'2026-09-01'},
  {id:434,name:'Unscheduled Server',role:'Server',grade:'Server',initials:'US',seniority:null}
 ],
 unmapped_count:0,
 windows:Array.from({length:7},(_,i)=>i===2?
  {start:18,end:52,configured:true,closed:false,provisional:false,open:'10:00',close:'01:00',closes_next_day:true}:
  {start:20,end:48,configured:false,closed:false,provisional:true}),
 f:Array.from({length:7},()=>Array.from({length:48},()=>[50,10]))
};
const sites=[{code:'MD',name:'Mount Dora',areas:['FOH']}];
const serverWeek=Array.from({length:7},(_,d)=>d===0?[[24,32]]:d===2?[[30,50]]:d===3?[[null,30]]:[]);
const hostWeek=Array.from({length:7},(_,d)=>d===1?[[20,40],[42,46]]:[]);
const key='rfshift-areas-v1:77:MD:FOH:2027-01-01';
const unscheduledWeek=Array.from({length:7},()=>[]);
const stored=JSON.stringify({ids:[432,433,434],shifts:[serverWeek,hostWeek,unscheduledWeek]});
const elements={};
let printed=0;
let eventHandlers={};
const document={getElementById(id){
 return elements[id]||(elements[id]={textContent:'',value:'',innerHTML:'',
  style:{values:{},setProperty(k,v){this.values[k]=v;}}});
}};
const context={
 document,
 localStorage:{getItem(id){return id===key?stored:null;},setItem(){}},
 window:{print(){printed++;},addEventListener(name,fn){eventHandlers[name]=fn;}},
 alert(){},location:{href:''},Date,console
};
const body=markup.split('<script>')[1].split('</script>')[0]
 .replace('SHIFT_JSON',JSON.stringify(seed))
 .replace('ALLOWED_SITES_JSON',JSON.stringify(sites));
vm.runInNewContext(body,context);
assert(elements.days.innerHTML.includes('Example Server'));
assert(elements.days.innerHTML.includes('ES</td>'));
vm.runInNewContext('printShiftOnePage()',context);
assert.strictEqual(printed,1);
const printedHtml=elements.printSheet.innerHTML;
assert(printedHtml.includes('Shift · Mount Dora · FOH'));
assert(printedHtml.includes('LOCAL DRAFT'));
assert(printedHtml.includes('Example Server'));
assert(printedHtml.includes('Example Host'));
assert(printedHtml.includes('Unscheduled Server'), 'Must include unscheduled employees');
assert(printedHtml.includes('including 1 without shifts'), 'Summary must count no-shift employees');
assert(printedHtml.includes('12PM–4PM'));
assert(printedHtml.includes('3PM–1AM (+1 day)'));
assert(printedHtml.includes('p-incomplete'));
assert(printedHtml.includes('p-bar'));
assert(printedHtml.includes('Friday'));
assert(printedHtml.includes('Thursday'));
assert.strictEqual((printedHtml.match(/<th class="p-day"/g)||[]).length,7); // seven day headers
assert.strictEqual((printedHtml.match(/class="p-employee"/g)||[]).length,3);
assert(printedHtml.includes('colspan="8"'));
assert(!printedHtml.includes('p-hours'), 'Print must not show hours total column');
assert(!printedHtml.includes('ore assegnate'), 'Print must not show aggregated hours');
assert(!printedHtml.includes('<th class="p-hours">Ore</th>'), 'No per-person hour sum');
const noShiftRow=printedHtml.match(/<tr class="p-employee"><td class="p-name" title="Server">Unscheduled Server<\/td>(.*?)<\/tr>/);
assert(noShiftRow,'Missing no-shift row');
assert.strictEqual((noShiftRow[1].match(/class="p-no-shift"/g)||[]).length,7);
assert(!noShiftRow[1].includes('p-hours'), 'Unscheduled employee must have no hours total');
assert.strictEqual(typeof eventHandlers.beforeprint,'function');
// Browser print (Ctrl+P) must re-render the saved week too.
elements.printSheet.innerHTML='';
eventHandlers.beforeprint();
assert(elements.printSheet.innerHTML.includes('Example Server'));
console.log('SHIFT_ONE_PAGE_LANDSCAPE_PRINT_FROM_LOCALSTORAGE_PASS');
