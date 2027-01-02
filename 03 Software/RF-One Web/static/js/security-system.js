(()=>{
const el=id=>document.getElementById(id), msg=t=>{el('signmsg').textContent=t}
if(!el('signmsg'))return
const enc=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'')
const dec=s=>Uint8Array.from(atob(s.replaceAll('-','+').replaceAll('_','/')),c=>c.charCodeAt(0))
async function api(action,extra={}){
 const data=new FormData()
 data.set('csrf_token',document.querySelector('input[name=csrf_token]').value)
 for(const [k,v] of Object.entries(extra))data.set(k,v)
 const r=await fetch('/security/'+action,{method:'POST',body:data,credentials:'same-origin'})
 if(!r.ok||r.redirected)throw Error('Retry')
 return r.json()
}
async function pass(reg){
 if(!window.PublicKeyCredential){msg('Open in Safari or Chrome or use email.');return}
 const o=await api('options',{kind:reg?'register':'login'})
 o.challenge=dec(o.challenge)
 if(reg)o.user.id=dec(o.user.id)
 const c=await navigator.credentials[reg?'create':'get']({publicKey:o})
 const r=c.response
 const response={clientDataJSON:enc(r.clientDataJSON)}
 if(reg){response.attestationObject=enc(r.attestationObject);response.transports=r.getTransports?.()||[]}
 else{response.authenticatorData=enc(r.authenticatorData);response.signature=enc(r.signature);response.userHandle=r.userHandle?enc(r.userHandle):null}
 await api('finish',{cred:JSON.stringify({id:c.id,rawId:enc(c.rawId),type:c.type,response,clientExtensionResults:c.getClientExtensionResults()})})
 if(reg){msg('Passkey ready. Next time choose Sign in with passkey.');el('rfadd').hidden=true}
 else location.replace(location.pathname==='/login' && new URLSearchParams(location.search).get('next')==='/admin/control-center' ? '/admin/control-center'+(location.hash==='#flussi'?'#flussi':location.hash==='#mobile-matrix'?'#mobile-matrix':'') : '/')
}
function bind(id,fn,err){
 const b=el(id);if(!b)return
 b.addEventListener(b.tagName==='FORM'?'submit':'click',async e=>{
 e.preventDefault();const btn=e.submitter||b;btn.disabled=true
 try{msg('Please wait…');await fn()}catch{msg(err||'Passkey unavailable or cancelled. Sign in with an email code and retry.')}finally{btn.disabled=false}
 })
}
bind('rfaccess',()=>pass(false))
bind('rfadd',()=>pass(true))
bind('rfremove',async()=>{if(confirm('Remove all your MyRF passkeys and alerts?')){await api('revoke');msg('Passkeys and devices removed.')}else msg('')})
const form=el('rfemail'),verify=el('rfverify'),button=form?.querySelector('button')
let ticker,until=0
function countdown(seconds){
 until=Date.now()+seconds*1000
 clearInterval(ticker)
 const draw=()=>{
  const left=Math.max(0,Math.ceil((until-Date.now())/1000))
  button.disabled=left>0
  button.textContent=left?'Resend code ('+Math.floor(left/60)+':'+String(left%60).padStart(2,'0')+')':(verify.hidden?'Send code':'Resend code')
  if(!left)clearInterval(ticker)
 }
 ticker=setInterval(draw,500);draw()
}
if(form)form.addEventListener('submit',async ev=>{
 ev.preventDefault()
 if(button.disabled||Date.now()<until)return
 button.disabled=true
 const retry=!verify.hidden
 msg(retry?'Requesting another code…':'Requesting your code…')
 try{
  const data=new FormData(form)
  data.set('email',el('rfaddress').value.trim());data.set('last',el('rflast').value.trim())
  const r=await fetch('/security/code',{method:'POST',credentials:'same-origin',body:data})
  if(r.status===429){const j=await r.json();countdown(j.retry);msg('Please wait before requesting another code.');return}
  if(r.status===503){msg('Email could not be sent. Please try again.');button.disabled=false;button.textContent='Resend code';return}
  if(!r.ok||r.redirected)throw Error()
  const j=await r.json()
  if(!j.ok)throw Error()
  verify.hidden=false;el('otp').value='';el('otp').focus()
  msg('If your details match Registry, check your inbox and spam folder for an email from rfone@romesflavours.com. Only the newest code works, for 5 minutes.')
  countdown(j.retry||30)
 }catch{button.disabled=false;msg('Could not confirm delivery. Reload and try again.')}
})

bind('rfverify',async()=>{
 await api('confirm',{code:el('otp').value.trim(),last:el('rflast').value})
 location.replace(location.pathname==='/login' && new URLSearchParams(location.search).get('next')==='/admin/control-center' ? '/admin/control-center'+(location.hash==='#flussi'?'#flussi':location.hash==='#mobile-matrix'?'#mobile-matrix':'') : '/?enroll=1')
},'Code invalid or expired. Check the details or request another code.')
})()
