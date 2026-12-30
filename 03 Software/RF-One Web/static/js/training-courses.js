/* Failed course saves retain the editor's fields and selected files. */
document.addEventListener('DOMContentLoaded',()=>{
 const form=document.getElementById('course-editor-form');if(!form)return;
 const list=document.getElementById('course-lessons'),template=document.getElementById('course-lesson-template');
 const error=document.getElementById('course-error');
 const number=()=>{const rows=[...list.children];rows.forEach((row,index)=>{
  row.querySelector('h4').textContent=`Lesson ${index+1}`;
  row.querySelector('[data-lesson-up]').disabled=index===0;
  row.querySelector('[data-lesson-down]').disabled=index===rows.length-1;
 });document.getElementById('add-course-lesson').disabled=rows.length>=30;};
 const add=(data={})=>{
  const row=template.content.firstElementChild.cloneNode(true);
  for(const [key,name] of Object.entries({title:'lesson_title',kind:'lesson_kind',url:'lesson_url',text:'lesson_text',file_id:'lesson_file_id'})){
   row.querySelector(`[name=${name}]`).value=data[key]??(key==='kind'?'text':'');
  }
  row.querySelector('[data-file-name]').textContent=data.filename?`Saved file: ${data.filename}. Select a file only to replace it.`:'';
  const show=()=>{const kind=row.querySelector('[name=lesson_kind]').value;
   row.querySelector('[data-lesson-field=text]').hidden=kind!=='text';
   row.querySelector('[data-lesson-field=url]').hidden=!['internal','link'].includes(kind);
   row.querySelector('[data-lesson-field=file]').hidden=kind!=='file';
  };
  row.querySelector('[name=lesson_kind]').addEventListener('change',show);show();
  row.querySelector('[data-lesson-remove]').addEventListener('click',()=>{row.remove();number();});
  row.querySelector('[data-lesson-up]').addEventListener('click',()=>{const previous=row.previousElementSibling;if(previous)list.insertBefore(row,previous);number();});
  row.querySelector('[data-lesson-down]').addEventListener('click',()=>{const next=row.nextElementSibling;if(next)list.insertBefore(next,row);number();});
  list.append(row);number();
 };
 const fill=(record=null)=>{
  form.reset();list.replaceChildren();error.hidden=true;
  const data=record?.data||{};
  form.elements.id.value=record?.id||'';form.elements.edit_revision.value=record?.edit_revision||0;
  for(const key of ['title','description','objective'])form.elements[key].value=data[key]||'';
  document.getElementById('course-editor-title').textContent=record?'Manage course':'New course';
  document.getElementById('course-version-note').textContent=record?.active_version?
   `Version ${record.active_version} remains available. Save draft keeps your changes; Make available creates the next version. Existing assignments retain their version.`:
   'Drafts are not shown in assignments. Complete the description, objective and at least one lesson before making the course available.';
  (data.lessons?.length?data.lessons:[{}]).forEach(add);
 };
 document.querySelectorAll('[data-open=course-editor]').forEach(button=>button.addEventListener('click',()=>fill(button.dataset.editCourse?JSON.parse(button.dataset.editCourse):null)));
 document.getElementById('add-course-lesson').addEventListener('click',()=>add());
 const draft=document.getElementById('course-draft-data');if(draft){fill(JSON.parse(draft.textContent));error.hidden=false;}
 form.addEventListener('submit',async event=>{
  event.preventDefault();error.hidden=true;
  const data=new FormData(form);data.set('action',event.submitter?.value||'draft');
  const files=[...data.getAll('lesson_file')];
  if(files.some(file=>file.size>25*1024*1024)||files.reduce((sum,file)=>sum+file.size,0)>29*1024*1024){error.textContent='Maximum 25 MB per file and approximately 29 MB of files per save. Save materials in smaller batches.';error.hidden=false;return;}
  const buttons=[...form.querySelectorAll('button[type=submit]')];buttons.forEach(button=>button.disabled=true);
  try{
   // The two buttons named "action" shadow form.action in browsers.
   const endpoint=form.getAttribute('action');
   if(!endpoint)throw new Error('Missing course save address. Contact support.');
   const response=await fetch(endpoint,{method:'POST',body:data,headers:{Accept:'application/json'}})
    .catch(()=>{throw new Error('Network error. Check the course list in another tab before retrying.');});
   const status=response.status;
   if(response.redirected&&['/login','/training/access'].includes(new URL(response.url).pathname))
    throw new Error('Sign in again in another tab, then retry here.');
   const result=response.headers.get('content-type')?.includes('application/json')
    ?await response.json().catch(()=>null):null;
   if(!response.ok){
    const reasons={
     400:'Check your entries. If this page has expired, copy your work before reopening it.',
     401:'Sign in again in another tab, then retry here.',
     403:'Access denied. Check your session and trainer permissions.',
     404:'Course save address not found. Contact support.',
     413:'Upload too large. Save fewer or smaller files.'
    };
    const message=typeof result?.error==='string'&&result.error||reasons[status]||
     (status>=500?'Server error. Check the course list before retrying.':'Course save request failed.');
    throw new Error(message+' (HTTP '+status+')');
   }
   if(!result?.redirect)throw new Error('Save unconfirmed (HTTP '+status+'). Check the course list in another tab before retrying.');
   window.location.reload();
  }catch(problem){error.textContent=(problem.message||'Save unconfirmed.')+' Your entries remain in this form.';error.hidden=false;error.scrollIntoView({block:'nearest'});buttons.forEach(button=>button.disabled=false);}
 });
});
