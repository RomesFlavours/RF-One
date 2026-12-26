(() => {
 const picker=document.getElementById('invoice-files');
 const camera=document.getElementById('extra-camera');
 const filesLabel=document.getElementById('files-label');
 if(picker && camera){
  camera.addEventListener('change',()=>{
   const all=new DataTransfer();
   Array.from(picker.files||[]).forEach(f=>all.items.add(f));
   Array.from(camera.files||[]).forEach(f=>all.items.add(f));
   picker.files=all.files;
   camera.value='';
   picker.dispatchEvent(new Event('change'));
  });
  picker.addEventListener('change',()=>{
   if(filesLabel) filesLabel.textContent=Array.from(picker.files||[])
    .map((f,i)=>`${i+1}. ${f.name}`).join('   ·   ')||'No pages selected';
  });
 }
 const viewer=document.getElementById('viewer');
 if(!viewer)return;
 const viewport=document.getElementById('viewport');
 const img=document.getElementById('viewer-image');
 const title=document.getElementById('viewer-title');
 const level=document.getElementById('zoom-level');
 let zoom=1,x=0,y=0,dragging=false,lastX=0,lastY=0;
 const pointers=new Map();
 let oldDistance=0;
 function render(){
  img.style.transform=`translate(-50%,-50%) translate(${x}px,${y}px) scale(${zoom})`;
  level.textContent=`${Math.round(zoom*100)}%`;
 }
 function setZoom(next){zoom=Math.max(.5,Math.min(7,next));render();}
 function show(src,caption){
  img.src=src;
  title.textContent=caption||'Original source';
  zoom=1;x=0;y=0;render();
  viewer.hidden=false;
  document.body.style.overflow='hidden';
 }
 function close(){viewer.hidden=true;img.removeAttribute('src');document.body.style.overflow='';pointers.clear()}
 document.querySelectorAll('[data-zoom]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.zoom,b.dataset.title)));
 document.getElementById('viewer-close').addEventListener('click',close);
 document.getElementById('zoom-in').addEventListener('click',()=>setZoom(zoom*1.3));
 document.getElementById('zoom-out').addEventListener('click',()=>setZoom(zoom/1.3));
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!viewer.hidden)close()});
 viewport.addEventListener('wheel',e=>{e.preventDefault();setZoom(zoom*(e.deltaY<0?1.13:.89))},{passive:false});
 viewport.addEventListener('pointerdown',e=>{
  viewport.setPointerCapture(e.pointerId);pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  if(pointers.size===1){dragging=true;lastX=e.clientX;lastY=e.clientY;viewport.classList.add('grabbing')}
  if(pointers.size===2){const a=Array.from(pointers.values());oldDistance=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y);dragging=false}
 });
 viewport.addEventListener('pointermove',e=>{
  if(!pointers.has(e.pointerId))return;
  pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  if(pointers.size===2){const a=Array.from(pointers.values());const next=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y);if(oldDistance>0)setZoom(zoom*next/oldDistance);oldDistance=next}
  else if(dragging){x+=e.clientX-lastX;y+=e.clientY-lastY;lastX=e.clientX;lastY=e.clientY;render()}
 });
 const up=e=>{pointers.delete(e.pointerId);if(!pointers.size){dragging=false;viewport.classList.remove('grabbing')}else if(pointers.size===1){const p=Array.from(pointers.values())[0];lastX=p.x;lastY=p.y;dragging=true}};
 viewport.addEventListener('pointerup',up);viewport.addEventListener('pointercancel',up);
})();
