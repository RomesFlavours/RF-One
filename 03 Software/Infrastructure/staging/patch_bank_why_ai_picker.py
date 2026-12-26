"""Patch only the existing WHY picker plus one read-only Bank suggestion endpoint.

Pinned-image overlay. Existing edit, save, consolidation and enrichment paths
are kept byte-for-byte unchanged outside this feature.
"""
from __future__ import annotations
from pathlib import Path
import sys


def once(s: str, old: str, new: str, label: str) -> str:
    count = s.count(old)
    if count != 1:
        raise AssertionError(f"{label}: expected 1 exact anchor, found {count}: {old[:100]!r}")
    return s.replace(old, new, 1)


def patch_python(src: str) -> str:
    s = once(src, "import bank_consolidation\n",
             "import bank_consolidation\nimport bank_why_ai\n", "python import")
    anchor = "    @app.post(URL+'/save')\n"
    new_route = '''    @app.post(URL+'/why-ai-suggest')
    @gate
    def why_ai_suggest():
        """Only suggest ACTIVE catalog IDs. No transaction data or database writes."""
        auth.require_csrf()
        question = request.form.get('query', '')
        if not isinstance(question, str) or not 3 <= len(question.strip()) <= 500:
            return jsonify(error='Scrivi una frase da 3 a 500 caratteri.'), 400
        with SessionFactory() as db:
            cats = catalog(db)
        fingerprint = _digest(cats)
        if request.form.get('catalogVersion') != fingerprint:
            return jsonify(error='Catalogo WHY aggiornato. Ricarica la pagina.'), 409
        try:
            suggestions = bank_why_ai.suggest_why(question, cats['why'])
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except bank_why_ai.WhyAIUnavailable as exc:
            return jsonify(error=str(exc)), 503
        return jsonify(suggestions=suggestions, catalogVersion=fingerprint)

'''
    s = once(s, anchor, new_route + anchor, "python route")
    compile(s, "bank_movements.py", "exec")
    return s


def patch_html(src: str) -> str:
    s = once(src,
        'placeholder="Cerca titolo, descrizione, codice o WHAT" autocomplete="off" autofocus><span id="whyCount" aria-live="polite"></span></div></div>',
        'placeholder="Parola o domanda: es. trasloco privato" autocomplete="off" autofocus>'
        '<button type="button" id="whyAskAI" class="wp-ask-ai" aria-label="Cerca con intelligenza artificiale">Chiedi all’AI</button>'
        '<span id="whyCount" aria-live="polite"></span></div>'
        '<div id="whyAIStatus" class="wp-ai-feedback" aria-live="polite" hidden></div></div>',
        "picker search bar")
    css = '''#whyPicker .wp-ask-ai{flex:none;white-space:nowrap;border-color:var(--olive-700);color:var(--olive-900);font-weight:650}
#whyPicker .wp-ask-ai:disabled{opacity:.55}
#whyPicker .wp-ai-feedback{font-size:13px;line-height:1.4;padding:7px 10px;margin-top:9px;
    background:var(--olive-050);border:1px solid var(--olive-300);border-radius:6px;overflow-wrap:anywhere}
#whyPicker .wp-ai-reason{display:block;font-size:12px;color:#555f49;margin-top:5px}
#whyPicker .wp-ai-mark{display:inline-block;font-size:11px;color:#435b31;font-weight:700;margin-bottom:3px}
@media(max-width:620px){#whyPicker .wp-search{flex-wrap:wrap}
    #whyPicker #whyQuery{flex-basis:100%}#whyPicker .wp-ask-ai{margin-left:0}}
'''
    s = once(s, "{% endraw %}</style>", css + "{% endraw %}</style>", "picker CSS")
    return s


def patch_js(src: str) -> str:
    start = "function pickWhy(row){"
    end = "\nfunction editCell(button,r,key){"
    count = src.count(start)
    if count != 1 or end not in src:
        raise AssertionError("WHY picker function boundary is missing or ambiguous")
    a = src.index(start)
    b = src.index(end, a)
    original = src[a:b]
    assert "query.oninput=draw;" in original
    assert "options.onclick=e=>" in original
    assert "save.onclick=()=>" in original
    replacement = r'''function pickWhy(row){
 const panel=$('whyPicker'), query=$('whyQuery'), options=$('whyOptions'), save=$('whySave');
 const ask=$('whyAskAI'), hint=$('whyAIStatus'), counter=$('whyCount');
 const initial=row?row.whyId:edits().why;
 let selected=initial, timer=null, controller=null, token=0, aiResults=null;
 const catalog=data.catalog.why;
 const items=[...lookup.why].map(([label,id])=>({label,id,...catalog[id]}));
 $('whyContext').textContent=row?[date(row.date),row.account,row.who||row.description,amount(row)].join(' · '):fmt(editing.length)+' movimenti selezionati';
 query.value=''; hint.hidden=true; hint.textContent='';
 function candidates(){
  if(aiResults!==null)return aiResults.map(s=>({
    id:s.id, label:catalog[s.id].name, ...catalog[s.id], aiReason:s.reason
  }));
  const words=norm(query.value).split(/ +/);
  return items.filter(y=>words.every(w=>norm([y.name,y.code,y.description,y.what].join(' ')).includes(w)));
 }
 function draw(){
  const visible=candidates();
  counter.textContent=aiResults===null?visible.length+' / '+items.length:visible.length+' suggerimenti AI';
  options.innerHTML=visible.map((y,i)=>{
    const explanation=y.aiReason
      ?'<span class="wp-ai-mark">'+(i===0?'★ Consigliato dall’AI':'Alternativa AI')+'</span>':'';
    return '<button type="button" class="wp-row" data-reason="'+y.id+'" aria-pressed="'+(y.id===selected)+'"><span>'+
      explanation+esc(y.name)+(y.description?'<span class="cp-sub">'+esc(y.description)+'</span>':'')+
      (y.aiReason?'<span class="wp-ai-reason">'+esc(y.aiReason)+'</span>':'')+
      '</span><span>'+esc(y.what||'—')+'</span></button>';
  }).join('')||'<div class="wp-empty">'+(aiResults===null?'Nessun WHY trovato.':'Nessun suggerimento sicuro: modifica la frase o cerca per parola.')+'</div>';
  $('whyList').scrollTop=0;
  update();
  return visible.length;
 }
 function update(){
  $('whySelected').textContent=selected?catalog[selected].name:'Scegli una causale';
  save.disabled=!selected||selected===initial||!options.querySelector('[data-reason="'+selected+'"]');
  save.textContent=row?(initial?'Sostituisci WHY':'Salva WHY'):'Seleziona';
 }
 function showHint(message){
  hint.hidden=!message;hint.textContent=message||'';
 }
 function clearAI(){
  token++;
  if(timer!==null){clearTimeout(timer);timer=null}
  if(controller){controller.abort();controller=null}
  aiResults=null;
 }
 function naturalPhrase(value,count){
  const q=value.trim();
  const words=q.split(/\s+/).filter(Boolean);
  return q.includes('?')||words.length>=5||
    /^(dimmi|quale|qual|suggerisci|consiglia|mostrami|come|quali|which|what|recommend|suggest|find|best)\b/i.test(q)||
    (count===0&&words.length>=3);
 }
 async function askAI(){
  if(!panel.open)return;
  const question=query.value.trim();
  if(!question)return;
  if(timer!==null){clearTimeout(timer);timer=null}
  if(controller)controller.abort();
  const mine=++token;
  controller=new AbortController();
  ask.disabled=true;
  showHint('AI: cerco le causali più adatte tra i WHY disponibili…');
  try{
   const res=await fetch('/bank/movimenti/why-ai-suggest',{
     method:'POST',
     body:new URLSearchParams({
       csrf_token:document.querySelector('meta[name=csrf]').content,
       query:question,catalogVersion:data.catalogVersion
     }), signal:controller.signal
   });
   const response=await res.json();
   if(mine!==token||!panel.open||question!==query.value.trim())return;
   if(!res.ok)throw Error(response.error||'La ricerca AI non è disponibile.');
   const valid=Array.isArray(response.suggestions)?response.suggestions.filter(x=>
     Number.isInteger(x.id)&&catalog[x.id]&&typeof x.reason==='string').slice(0,3):[];
   aiResults=valid;
   showHint(valid.length
    ?'Suggerimenti AI, non classificazioni automatiche. Seleziona il WHY da salvare.'
    :'L’AI non ha trovato una causale sufficientemente adatta: prova a precisare la richiesta.');
   draw();
  }catch(error){
   if(mine===token&&error.name!=='AbortError'){
    aiResults=null;draw();
    showHint(error.message||'Ricerca AI non disponibile; usa la ricerca per parola.');
   }
  }finally{if(mine===token){ask.disabled=false;controller=null}}
 }
 function queryChanged(){
  clearAI();showHint('');
  const count=draw();
  if(naturalPhrase(query.value,count)&&query.value.trim().length>=9){
    showHint('Frase rilevata: ricerca AI tra i WHY attivi…');
    timer=setTimeout(askAI,850);
  }
 }
 options.onclick=e=>{
  const b=e.target.closest('button[data-reason]');if(!b)return;
  options.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed','false');
  selected=Number(b.dataset.reason);b.setAttribute('aria-pressed','true');update();
 };
 query.oninput=queryChanged;
 query.onkeydown=e=>{
  if(e.key==='Escape'){e.preventDefault();panel.close();return}
  if(e.key==='Enter'){
    e.preventDefault();
    if(naturalPhrase(query.value,options.querySelectorAll('[data-reason]').length)&&aiResults===null){
      askAI();return;
    }
    options.querySelector('button[data-reason]')?.focus();
  }else if(e.key==='ArrowDown'){
    e.preventDefault();options.querySelector('button[data-reason]')?.focus();
  }
 };
 options.onkeydown=e=>{
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){
   e.preventDefault();(e.key==='ArrowDown'?e.target.nextElementSibling:e.target.previousElementSibling||query)?.focus();
  }
 };
 ask.onclick=askAI;
 panel.onclose=()=>{clearAI();showHint('');ask.disabled=false};
 $('whyCancel').onclick=()=>panel.close();
 save.onclick=()=>{
  if(save.disabled)return;
  panel.close();
  if(row)commitCell(row,'why',selected,!!initial);
  else{$('setwhy').value=items.find(y=>y.id===selected).label;$('setwhy').dispatchEvent(new Event('input'))}
 };
 draw();panel.showModal();query.focus();options.querySelector('[aria-pressed=true]')?.scrollIntoView({block:'center'});
}'''
    return src[:a] + replacement + src[b:]


if __name__ == "__main__":
    if len(sys.argv)!=7:
        raise SystemExit("usage: patch PY_IN PY_OUT HTML_IN HTML_OUT JS_IN JS_OUT")
    pi,po,hi,ho,ji,jo=map(Path,sys.argv[1:])
    po.write_text(patch_python(pi.read_text(encoding="utf8")),encoding="utf8")
    ho.write_text(patch_html(hi.read_text(encoding="utf8")),encoding="utf8")
    jo.write_text(patch_js(ji.read_text(encoding="utf8")),encoding="utf8")
    print("BANK_WHY_AI_PICKER_PATCH_OK",po.stat().st_size,ho.stat().st_size,jo.stat().st_size)
