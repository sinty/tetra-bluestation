"""Read-only MAC/LLC/CMCE analysis of CRC-verified downlink control blocks.

The physical decoder's JSON is the sole source of message bits. This is a lab
subset, not a general TETRA receiver: unknown/encrypted formats are reported.
"""
import argparse
import bisect
import collections
import json
from pathlib import Path

SLOT_SECONDS=255/18000

class Bits:
    def __init__(self,text):self.text=text;self.pos=0
    def take(self,n):
        if n<0 or self.pos+n>len(self.text):raise ValueError('Truncated field')
        s=self.text[self.pos:self.pos+n];self.pos+=n;return s
    def number(self,n):return int(self.take(n),2)
    def optional(self,n):return self.number(n) if self.number(1) else None

def sync(block):
    s=block['bits']
    if len(s)!=60:raise ValueError('Wrong BSCH size')
    t=int(s[10:12],2);f=int(s[12:17],2);m=int(s[17:23],2)
    if not 1<=f<=18 or not 1<=m<=60:raise ValueError('Invalid BSCH time')
    return {'seconds':block['seconds'],'slot':((m-1)*18+f-1)*4+t,
            'mcc':int(s[31:41],2),'mnc':int(s[41:55],2),'colour':int(s[4:10],2)}

def continuity(blocks):
    points=[]
    for b in blocks:
        if b['channel']=='Bsch':
            try:points.append(sync(b))
            except ValueError:pass
    points.sort(key=lambda b:b['seconds'])
    gaps=[]
    for a,b in zip(points,points[1:]):
        slots=(b['slot']-a['slot'])%(60*18*4)
        if not slots:continue
        observed=b['seconds']-a['seconds'];expected=slots*SLOT_SECONDS
        gaps.append({'seconds':b['seconds'],'slot_delta':slots,'expected_seconds':expected,'observed_seconds':observed,'shortfall_seconds':expected-observed})
    return points,{'sync_blocks':len(points),'intervals':len(gaps),'network':sorted({(s['mcc'],s['mnc'],s['colour']) for s in points}),
        'expected_elapsed_seconds':sum(g['expected_seconds'] for g in gaps),'recorded_elapsed_seconds':sum(g['observed_seconds'] for g in gaps),
        'total_shortfall_seconds':sum(g['shortfall_seconds'] for g in gaps),'largest_absolute_interval_error_seconds':max((abs(g['shortfall_seconds']) for g in gaps),default=None),
        'first_intervals':gaps[:8]}

def channel_allocation(b):
    start=b.pos;b.take(2+4);uldl=b.number(2);b.take(1+1+12)
    if b.number(1):b.take(10)
    if b.number(2)==0:b.take(2)
    if uldl==0:raise ValueError('Augmented channel allocation unsupported')
    return b.text[start:b.pos]

def strip_fill(body,present):
    if not present:return body
    at=body.rfind('1')
    if at<0:raise ValueError('Missing fill delimiter')
    return body[:at]

def mac(text):
    b=Bits(text);kind=b.number(2);header={'kind':kind}
    if kind==0:
        fill=b.number(1);b.take(1);header['encryption']=b.number(2);b.take(1)
        length=b.number(6);address_type=b.number(3);header.update(length=length,address_type=address_type)
        if address_type==0:return dict(header,null=True,consumed=16)
        if address_type in (1,3,4,5,6,7):header['ssi']=b.number(24)
        if address_type in (2,5,7):header['event_label']=b.number(10)
        if address_type==6:header['usage_marker']=b.number(6)
        if b.number(1):b.take(4)
        if b.number(1):b.take(8)
        if b.number(1):header['allocation_bits']=channel_allocation(b)
        header['fragment_start']=length==63
        if length==62:raise ValueError('MAC-RESOURCE length 62 unsupported')
        if length==63:
            if fill:raise ValueError('Fill in fragment start')
            end=len(text)
        elif 1<=length<=58:end=length*8
        else:raise ValueError('Reserved MAC-RESOURCE length')
    elif kind==1:
        end_fragment=b.number(1);fill=b.number(1);header['fragment_end']=bool(end_fragment)
        if end_fragment:
            b.take(1);length=b.number(6)
            if not 1<=length<=58:raise ValueError('Invalid MAC-END length')
            if b.number(1):b.take(8)
            if b.number(1):header['allocation_bits']=channel_allocation(b)
            end=length*8
        else:end=len(text)
    else:raise ValueError('Other MAC PDU')
    if not b.pos<=end<=len(text):raise ValueError('Invalid MAC length')
    return dict(header,header_bits=b.pos,consumed=end,payload=strip_fill(text[b.pos:end],fill))

def inform(text):
    b=Bits(text)
    if b.number(6)!=3 or b.number(5)!=17:raise ValueError('Not SS-TPI INFORM')
    result={'clir':b.number(1),'facility_bits':len(text)}
    if not result['clir']:
        scheme=b.number(7);length=b.number(8);name=b.take(length)
        result.update(scheme=scheme,name_bits=length)
        if scheme==1 and length%8==0:result['name']=bytes(int(name[i:i+8],2) for i in range(0,length,8)).decode('latin-1')
        else:result['name_raw_bits']=name
    result['remaining_optional_bits']=text[b.pos:]
    return result

def cmce(text):
    b=Bits(text);kind=b.number(5);result={'type':kind,'bits':text}
    if kind in (7,11):
        result.update(kind='D-SETUP' if kind==7 else 'D-TX GRANTED',call_id=b.number(14))
        if kind==7:
            b.take(4+1+1+8);result['transmission_grant']=b.number(2)
            result['transmission_request_permission']=b.number(1);b.take(4)
        else:
            result['transmission_grant']=b.number(2)
            result['transmission_request_permission']=b.number(1)
            result['encryption_control']=b.number(1)
            if b.number(1):raise ValueError('Nonzero D-TX GRANTED reserved bit')
        if b.number(1):
            b.optional(6)
            if kind==7:b.optional(24)
            party_type=b.optional(2)
            if party_type in (1,2):result['talking_ssi']=b.number(24)
            if party_type==2:b.take(24)
            fields=[]
            while b.number(1):
                field=b.number(4);length=b.number(11);data=b.take(length)
                fields.append({'id':field,'bits':length})
                if field==3:result['tpi']=inform(data)
            result['type3_fields']=fields
    elif kind==15:
        result['kind']='D-SDS-DATA';party_type=b.number(2)
        if party_type in (1,2):result['source_ssi']=b.number(24)
        if party_type==2:b.take(24)
        short=b.number(2);length=b.number(11) if short==3 else (16,32,64)[short]
        payload=b.take(length);result['sds_bits']=length
        if length%8==0:
            body=bytes(int(payload[i:i+8],2) for i in range(0,length,8));result['sds_hex']=body.hex()
            if len(body)>=4 and body[0]==220:result.update(pid=220,message_reference=body[2],encoding=body[3],text=body[4:].decode('latin-1'))
        if b.number(1):raise ValueError('Optional SDS fields unsupported')
    else:return result
    if b.pos!=len(text):raise ValueError('Unexpected CMCE trailing bits')
    return result

def llc(text):
    b=Bits(text)
    if b.number(1):raise ValueError('Advanced LLC unsupported')
    fcs=b.number(1);kind=b.number(2)
    if kind==0:b.take(2)
    elif kind in (1,3):b.take(1)
    body=text[b.pos:]
    if fcs:
        if len(body)<32:raise ValueError('Missing LLC FCS')
        content=body[:-32];crc=0xffffffff
        if len(content)<32:crc=(crc<<(32-len(content)))&0xffffffff
        for bit in content:
            feedback=(int(bit)^(crc>>31))&1;crc=(crc<<1)&0xffffffff
            if feedback:crc^=0x04c11db7
        if ((~crc)&0xffffffff)!=int(body[-32:],2):raise ValueError('Wrong LLC FCS')
        body=content
    result={'llc_type':kind,'llc_fcs':bool(fcs),'llc_bits':len(text)}
    if len(body)<3:return result
    protocol=int(body[:3],2);result['mle_protocol']=protocol
    if protocol==2:result['cmce']=cmce(body[3:])
    return result

def analyze(data):
    points,clock=continuity(data['blocks']);times=[p['seconds'] for p in points]
    def stream(block):
        if not points:return None
        at=bisect.bisect_left(times,block['seconds']);near=min(points[max(0,at-1):at+1],key=lambda p:abs(p['seconds']-block['seconds']))
        delta=round((block['seconds']-near['seconds'])/SLOT_SECONDS)
        return (near['slot']+delta)%4+1
    pending={};messages=[];errors=collections.Counter();resources=[]
    blocks=sorted((b for b in data['blocks'] if b['channel']!='Bsch'),key=lambda b:(b['seconds'],0 if b['channel'] in ('Stch1','SchF','SyncSch') else 1))
    for block in blocks:
        text=block['bits'];position=0;ts=stream(block)
        while len(text)-position>=16:
            try:item=mac(text[position:])
            except ValueError as exc:errors[str(exc)]+=1;break
            if item.get('null'):break
            item.update(seconds=block['seconds'],channel=block['channel'],timeslot=ts)
            resources.append({k:v for k,v in item.items() if k!='payload'})
            position+=item['consumed']
            if item.get('encryption',0):errors['Encrypted resource']+=1;continue
            payload=None;parts=[item]
            if item['kind']==0:
                if item.get('fragment_start'):pending[ts]=[item];continue
                pending.pop(ts,None);payload=item['payload']
            else:
                chain=pending.get(ts)
                if not chain or item['seconds']-chain[0]['seconds']>1.1:errors['Unmatched fragment']+=1;continue
                chain.append(item)
                if not item.get('fragment_end'):continue
                parts=pending.pop(ts);payload=''.join(p['payload'] for p in parts)
            if not payload:continue
            record={'seconds':parts[0]['seconds'],'timeslot':ts,'dest_ssi':parts[0].get('ssi'),'physical_crc_valid':True,'fragments':len(parts),'channels':[p['channel'] for p in parts],'mac_parts':[{k:v for k,v in p.items() if k!='payload'} for p in parts]}
            try:record.update(llc(payload))
            except ValueError as exc:errors[str(exc)]+=1;continue
            messages.append(record)
    return {'source':'Independent RTL IQ; CCH CRC checks precede MAC/LLC/CMCE parsing','continuity':clock,'decoded_messages':messages,'resources':resources,'parse_errors':dict(errors),'unfinished_fragments':len(pending)}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('input',type=Path);p.add_argument('--output',required=True,type=Path);args=p.parse_args()
    result=analyze(json.loads(args.input.read_text(encoding='utf-8')))
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'continuity':result['continuity'],'messages':[m for m in result['decoded_messages'] if 'cmce' in m],'parse_errors':result['parse_errors']},ensure_ascii=False,indent=2))
