/* Browser-local Shift copy week tests. Uses actual saved Shift storage format. */
const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const html=fs.readFileSync(process.argv[2],'utf8');
const script=html.split('<script>')[1].split('</script>')[0]
 .replace('COPY_ACCOUNT_ID','77')
 .replace('COPY_ALLOWED_SCOPES',JSON.stringify([
    {code:'WP',area:'FOH',name:'Winter Park'},
    {code:'WP',area:'BOH',name:'Winter Park'},
    {code:'MD',area:'FOH',name:'Mount Dora'},
    {code:'MD',area:'BOH',name:'Mount Dora'},
 ]));
const source='2027-01-08',target='2027-01-01';
const prefix='rfshift-areas-v1:77:';
const key=(site,area,week)=>prefix+site+':'+area+':'+week;
const shifts=parts=>Array.from({length:7},(_,day)=>day===0?parts:[]);
const sourceWP=JSON.stringify({ids:[1,2],shifts:[
 shifts([[23,37],[40,45]]),shifts([[null,36]])
]});
const sourceMD=JSON.stringify({ids:[33],shifts:[
 shifts([[26,44]])
]});
const destMD=JSON.stringify({ids:[33],shifts:[
 shifts([[19,30]])
]});
const map=new Map([
 [key('WP','FOH',source),sourceWP],
 [key('MD','FOH',source),sourceMD],
 [key('MD','FOH',target),destMD],
 ['unrelated-entry','do not change']
]);
const elements={};
const on={};
let ask=false,askCount=0;
function el(id){
 return elements[id]||(elements[id]={
  value:id==='sourceWeek'?source:id==='targetWeek'?target:'',
  innerHTML:'',textContent:'',disabled:false,className:'',
  addEventListener(name,callback){on[id+':'+name]=callback;}
 });
}
const context={
 document:{getElementById:el},
 localStorage:{
  getItem:k=>map.has(k)?map.get(k):null,
  setItem:(k,v)=>{map.set(k,v);},
  removeItem:k=>{map.delete(k);}
 },
 window:{confirm:()=>{askCount++;return ask;}},
 Date,JSON,Set,Math,Number,encodeURIComponent,console
};
vm.runInNewContext(script+'\n;globalThis.__copy={copyPlan,copyRender,copyExecute,copyValidFriday,copyKey};',context);
const api=context.__copy;
assert.strictEqual(api.copyValidFriday(source),true);
assert.strictEqual(api.copyValidFriday(target),true);
assert.strictEqual(api.copyValidFriday('2027-01-09'),false);
assert.strictEqual(api.copyValidFriday('2027-02-30'),false);
assert.strictEqual(api.copyPlan().eligible.length,2);
assert.strictEqual(map.get(key('WP','FOH',target)),undefined,'No auto-copy on page load');
assert(el('copyPreview').innerHTML.includes('Winter Park'));
assert(el('copyPreview').innerHTML.includes('Mount Dora'));
assert(el('copyPreview').innerHTML.includes('No destination draft'));
assert(el('copyPreview').innerHTML.includes('1 employee(s), 1 shift(s)'));
assert.strictEqual(api.copyExecute(),false,'Cancel must not copy');
assert.strictEqual(map.get(key('MD','FOH',target)),destMD);
ask=true;
assert.strictEqual(api.copyExecute(),true);
assert.strictEqual(askCount,2);
assert.strictEqual(map.get(key('WP','FOH',target)),sourceWP);
assert.strictEqual(map.get(key('MD','FOH',target)),sourceMD);
assert.strictEqual(map.get(key('MD','BOH',target)),undefined);
assert.strictEqual(map.get(key('WP','BOH',target)),undefined);
assert.strictEqual(map.get('unrelated-entry'),'do not change');
assert.strictEqual(map.get(key('WP','FOH',source)),sourceWP,'Source week must remain identical');
assert.strictEqual(map.get(key('MD','FOH',source)),sourceMD,'Source week must remain identical');
assert(el('copyResult').innerHTML.includes('Copied 2 schedule(s)'));
assert(el('copyResult').innerHTML.includes('start=2027-01-01'));
el('targetWeek').value=source;
api.copyRender();
assert.strictEqual(el('copyAction').disabled,true,'Same source/target blocked');
el('targetWeek').value=target;
map.set(key('MD','BOH',source),'garbled JSON');
api.copyRender();
assert(el('copyPreview').innerHTML.includes('Invalid saved draft'));
assert.strictEqual(api.copyPlan().eligible.length,2);
console.log('SHIFT_COPY_JAN08_TO_JAN01_BROWSER_TEST_PASS');
