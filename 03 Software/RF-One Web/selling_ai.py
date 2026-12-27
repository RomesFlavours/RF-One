"""AI proposes a constrained change. The matrix always computes prices locally."""
import json
from selling_engine import configure

def draft(instruction, scopes, generate=None):
    if not instruction.strip() or len(instruction)>1800:
        raise ValueError('Enter up to 1800 characters.')
    if generate is None:
        from rfone_data_store.bank_reconciliation import ai_rules
        generate=ai_rules.default_generate()
    prompt="""Interpret an Italian or English restaurant KPI request. Return only JSON.
The only operations are average historical sale price per bottle or glass of wine per Server,
separately by location and lunch (Morning) or dinner (Evening). Apply exactly to all selected scopes.
Each price = total price times quantity summed / total units before general discounts.
Return {"bottle":{"weight":5,"minimum":5},"glass":{"weight":5,"minimum":5}}.
Include only requested formats. Set weight in percent and minimum units only when explicitly specified,
otherwise omit the field. Unspecified fields remain unchanged. Remaining non-price weights scale proportionally.
If unsupported, ambiguous or requested scopes differ, return {"error":"explanation"}.
Selected scopes: """+str(scopes)+"\nUser request: "+instruction
    prompt+='\nOUTPUT CONTRACT: Output exactly one JSON object. Start with { and end with }. No markdown, commentary or explanation.'
    try:
        raw=generate(prompt)
    except Exception as exc:
        # A provider can wrap the object in explanatory text. Retry once with
        # the same staging model and accept only a single isolated JSON block.
        import os,re
        if 'unparsable response' not in str(exc) or os.getenv('RFONE_AI_PROVIDER','').upper()!='BEDROCK':
            raise
        import boto3
        from botocore.config import Config
        client=boto3.client('bedrock-runtime',region_name=os.getenv('AWS_REGION','us-east-1'),
            config=Config(read_timeout=22,connect_timeout=4,retries={'total_max_attempts':1}))
        response=client.converse(modelId=os.environ['RFONE_BEDROCK_MODEL_ID'],
            messages=[dict(role='user',content=[dict(text=prompt)])],
            inferenceConfig=dict(maxTokens=800,temperature=0))
        if response.get('stopReason')!='end_turn':raise
        answer=''.join(x.get('text','') for x in response['output']['message']['content']).strip()
        blocks=re.findall(r'```(?:json)?\s*(\{.*?\})\s*```',answer,re.S)
        try:raw=json.loads(blocks[0] if len(blocks)==1 else answer)
        except ValueError:raise ValueError('AI could not produce a valid rule. Please rephrase.')
    try:
        obj=raw
        if not isinstance(obj,dict) or not obj or set(obj)-{'bottle','glass'}:raise ValueError
        for values in obj.values():
            if not isinstance(values,dict) or set(values)-{'weight','minimum'}:raise ValueError
            if any(type(n) not in (float,int) for n in values.values()):raise ValueError
        return obj
    except (ValueError,AttributeError):
        raise ValueError('Specify average wine price by bottle or glass, weights and minimum units for the selected filters.')

def apply_spec(old,spec):
    rules={k:list(v) for k,v in old.items()}
    for key,change in spec.items():
        for i,name in [(0,'weight'),(2,'minimum')]:
            if name in change:rules[key][i]=change[name]
    remaining=100-rules['glass'][0]-rules['bottle'][0]
    base=sum(v[0] for k,v in rules.items() if k not in ('glass','bottle'))
    if remaining<0 or (not base and remaining):
        raise ValueError('Review the weight allocation in KPI settings.')
    for k,v in rules.items():
        if k not in ('glass','bottle') and base:v[0]=round(v[0]*remaining/base,7)
    return configure({k+'_'+f:v[i] for k,v in rules.items() for i,f in enumerate(('weight','target','minimum','cap'))})
