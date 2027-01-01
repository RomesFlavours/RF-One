"""OpenAI Responses API adapter; credentials never leave Python server."""
import base64, json, os, re, urllib.request, urllib.error
from jsonschema import validate as validate_schema

def obj(props):
    return {"type":"object","properties":props,"required":list(props),"additionalProperties":False}
def arr(item): return {"type":"array","items":item}
STR={"type":"string"}
BOOL={"type":"boolean"}
INT={"type":"integer"}
REF=obj({"segment_id":STR,"quote":STR})
UNIT=obj({"title":STR,"statement":STR,"conditions":STR,"exceptions":STR,"observable_objective":STR,"suggested_use":{"type":"string","enum":["learning","priority","scenario","procedure","other"]},"refs":arr(REF)})
EXTRACT=obj({"units":arr(UNIT),"warnings":arr(STR)})
ITEM=obj({"slot":STR,"prompt":STR,"options":arr(STR),"correct_index":INT,"rationale":STR})
FAMILY=obj({"title":STR,"lesson":STR,"items":arr(ITEM)})
TRANSCRIBE=obj({"text":STR,"complete":BOOL,"warnings":arr(STR)})

class AIError(RuntimeError): pass

class OpenAIClient:
    def __init__(self, key=None, model=None, transport=None):
        self.key=key or os.getenv("OPENAI_API_KEY","")
        self.model=model or os.getenv("OPENAI_MODEL","gpt-4.1-mini")
        self.transport=transport or urllib.request.urlopen
        self.endpoint="https://api.openai.com/v1/responses"
        self.usage={"input_tokens":0,"output_tokens":0,"calls":0}
    def call(self,name,schema,instructions,content,max_output=6500):
        if not self.key: raise AIError("OPENAI_API_KEY non configurata. Avvia il server con una chiave API del tuo progetto.")
        body={"model":self.model,"store":False,"instructions":instructions,
              "input":[{"role":"user","content":content}],
              "text":{"format":{"type":"json_schema","name":name,"strict":True,"schema":schema}},
              "max_output_tokens":max_output}
        req=urllib.request.Request(self.endpoint,data=json.dumps(body,ensure_ascii=False).encode(),
            headers={"Authorization":"Bearer "+self.key,"Content-Type":"application/json"},method="POST")
        try:
            with self.transport(req,timeout=180) as response:
                result=json.loads(response.read())
        except urllib.error.HTTPError as e:
            # Give status and provider error code, but omit provider text that may contain source or credentials.
            code=""; 
            try:
                code=str(json.loads(e.read()).get("error",{}).get("code",""))[:100]
            except Exception: pass
            raise AIError(f"OpenAI API HTTP {e.code} ({code or 'errore'}). Verifica abilitazione modello, chiave, quota e limiti.") from None
        except (urllib.error.URLError,TimeoutError,OSError) as e:
            raise AIError("Connessione API non riuscita o scaduta. Verifica rete e riprova.") from None
        u=result.get("usage") or {}
        self.usage["calls"]+=1
        for k in ("input_tokens","output_tokens"): self.usage[k]+=int(u.get(k,0) or 0)
        if result.get("status")!="completed": raise AIError("Risposta API incompleta: "+str(result.get("incomplete_details",{}).get("reason","stato non completato")))
        chunks=[]
        for response in result.get("output",[]):
            if response.get("type")!="message": continue
            for c in response.get("content",[]):
                if c.get("type")=="refusal": raise AIError("Il modello non ha restituito contenuto utilizzabile.")
                if c.get("type")=="output_text": chunks.append(c.get("text",""))
        if not chunks: raise AIError("Risposta API senza output strutturato.")
        try:
            parsed=json.loads("".join(chunks));validate_schema(parsed,schema)
        except Exception: raise AIError("Output AI non conforme allo schema; riprovare o restringere il contenuto.") from None
        return parsed

def text_content(value): return [{"type":"input_text","text":value}]
def file_content(name,data,mime):
    encoded=base64.b64encode(data).decode()
    if mime.startswith("image/"):
        return {"type":"input_image","image_url":f"data:{mime};base64,{encoded}","detail":"high"}
    return {"type":"input_file","filename":name,"file_data":f"data:{mime};base64,{encoded}"}
