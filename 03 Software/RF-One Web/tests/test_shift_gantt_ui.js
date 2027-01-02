// Isolated renderer regression: verifies opening-hour Gantt, half-hour cells,
// next-day times, dollars header and end-after-start validation without a browser.
const fs=require('fs');
const vm=require('vm');
const path=require('path');
const assert=require('assert');

const markup=fs.readFileSync(process.argv[2]||path.join(__dirname,'..','rf_shift.html'),'utf8');
const script=markup.split('<script>')[1].split('</script>')[0];
const forecast=Array.from({length:7},()=>Array.from({length:48},()=>[100,12]));
const windows=Array.from({length:7},(_,i)=>(
 i===1?{start:16,end:52,closed:false,configured:true,open:'09:00',close:'01:00',closes_next_day:true,provisional:false}:
 i===3?{start:null,end:null,closed:true,configured:true,provisional:false}:
 {start:20,end:46,closed:false,configured:true,open:'11:00',close:'22:00',provisional:false}
));
const seed={site:'WP',account:999,area:'FOH',start:'2027-01-01',
 roster:[{id:1,name:'Demo Server',initials:'DS',grade:'Server',role:'Server',seniority:'2024-01-01'}],
 unmapped_count:0,windows,f:forecast,dates:Array.from({length:7},()=>['2026-12-01'])};
const sites=[{code:'WP',name:'Winter Park',areas:['FOH','BOH']}];
const elements={};
const storage={};
const alerts=[];
const context={
 document:{getElementById(id){return elements[id]||(elements[id]={innerHTML:'',textContent:'',value:''});}},
 localStorage:{getItem(k){return storage[k]||null;},setItem(k,v){storage[k]=v;}},
 location:{href:''},
 alert:(msg)=>alerts.push(msg),
 console,
 Date,
};
const compiled=script
 .replace('SHIFT_JSON',JSON.stringify(seed))
 .replace('ALLOWED_SITES_JSON',JSON.stringify(sites))+
 '\n;globalThis.__ui={timeLabel,shortTime,openingTime,printedTime,windowFor,setTime,counts,displayDay,shifts,options};';
vm.runInNewContext(compiled,context);
const ui=context.__ui;
assert.equal(ui.timeLabel(0),'12:00 AM');
assert.equal(ui.timeLabel(24),'12:00 PM');
assert.equal(ui.timeLabel(48),'12:00 AM (+1 day)');
assert.equal(ui.shortTime(0),'12AM');
assert.equal(ui.shortTime(21),'10:30AM');
assert.equal(ui.openingTime('23:15'),'11:15 PM');
assert.equal(ui.printedTime(48),'12AM (+1 day)');
assert(ui.options(null,false,0).includes('10:00 AM'));
assert(ui.options(null,false,0).includes('10:30 AM'));
assert.equal(ui.windowFor(0).start,20);
assert.equal(ui.windowFor(0).end,46);
assert.equal(ui.windowFor(1).end,52);
assert.equal(ui.timeLabel(50),'1:00 AM (+1 day)');
assert.equal(ui.timeLabel(-1),'11:30 PM (-1 day)');
assert(ui.displayDay(3).includes('Closed according to Legal Entity'));
assert(ui.displayDay(0).includes('Opens 11:00 AM · closes 10:00 PM'));
assert(ui.displayDay(1).includes('closes 1:00 AM (next day)'));
assert.equal((ui.displayDay(0).match(/class="slot-time"/g)||[]).length,26);
assert.equal((ui.displayDay(1).match(/class="slot-time"/g)||[]).length,36);
ui.setTime(0,0,0,'start','28');
assert.equal(ui.shifts[0][0][0][0],28);
ui.setTime(0,0,0,'end','26');
assert.equal(alerts.length,1);
assert.equal(ui.shifts[0][0][0][1],null);
ui.setTime(0,0,0,'end','34');
assert.equal(ui.shifts[0][0][0][1],34);
ui.setTime(0,0,0,'start','34');
assert.equal(alerts.length,2);
assert.equal(ui.shifts[0][0][0][0],28);
assert(ui.displayDay(0).includes('<td class="slot"'));
assert(ui.displayDay(0).includes('DS</td>'));
assert(ui.displayDay(0).includes('$100'));
console.log('SHIFT_GANTT_JS_TEST_PASS');
