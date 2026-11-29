"""Independent decoding of logged DGNA D-FACILITY; this is not RF decoding."""
from pathlib import Path
import json,re,sys
class Bits:
 def __init__(self,text):self.text,self.pos=text,0
 def take(self,n):
  assert self.pos+n<=len(self.text),'truncated PDU'
  value=self.text[self.pos:self.pos+n];self.pos+=n;return value
 def number(self,n):return int(self.take(n),2)
 def optional(self,n):return self.number(n) if self.number(1) else None
def decode(text):
 b=Bits(text)
 assert b.number(5)==16
 assert b.number(4)==1
 length=b.number(11)
 ss=Bits(b.take(length))
 result={'cmce_bits':len(text),'ss_bits':length}
 assert ss.number(6)==22
 kind=ss.number(5);result['kind']=kind
 assert kind in [7,9]
 assert ss.number(5)==1,'only one group permitted'
 result['gssi']=ss.number(24)
 assert result['gssi']==909001
 assert ss.number(1)==0
 if kind==7:
  result['mode']=ss.number(3)
  assert ss.number(1)==1
  result['class']=ss.optional(3)
  assert ss.number(1)==1
  assert ss.number(7)==1
  name_length=ss.number(8)
  assert name_length%8==0
  result['name']=''.join(chr(ss.number(8)) for _ in range(name_length//8))
  assert ss.number(3)==0
 result['ack_requested']=bool(ss.number(1))
 assert ss.number(1)==0 and ss.pos==len(ss.text)
 assert b.number(1)==0 and b.pos==len(text)
 return result
def decode_ack(text):
 b=Bits(text)
 assert b.number(4)==3,'only BL-ACK without FCS handled'
 nr=b.number(1)
 assert b.number(3)==2,'not CMCE MLE discriminator'
 assert b.number(5)==16,'not U-FACILITY'
 assert b.number(2)==0
 assert b.number(4)==1
 length=b.number(11);ss=Bits(b.take(length))
 assert ss.number(6)==22
 kind=ss.number(5);assert kind in [8,10]
 assert ss.number(5)==1
 gssi=ss.number(24)
 assert ss.number(1)==0
 result={'kind':kind,'gssi':gssi,'result':ss.number(2),'llc_nr':nr,'ss_bits':length}
 if kind==8:result['attached']=bool(ss.number(1))
 else:result['complete']=bool(ss.number(1))
 assert ss.number(1)==0 and ss.pos==len(ss.text)
 assert b.number(1)==0 and b.pos==len(text)
 result['raw_bits']=text
 return result
def main():
 result=[];acks=[];last_source=None
 for line in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():
  if 'TmaUnitdataInd(' in line:
   source=re.search(r'main_address: TetraAddress \{ ssi: (\d+)',line)
   if source:last_source=int(source.group(1))
  if 'BL-ACK PDU with unexpected payload' in line:
   raw=re.search(r'ignoring extra bits: ([01^]+)',line)
   ack=decode_ack(raw.group(1).replace('^',''))
   ack['observed_source_issi']=last_source
   acks.append(ack)
  if 'DGNA LAB TX ' in line:
   m=re.search(r'bits=\^?([01]+)\s*$',line)
   if not m:raise ValueError('DGNA TX line has no complete bit string')
   packet=decode(m.group(1));packet['raw_bits']=m.group(1)
   packet['requested_dest']=int(re.search(r'dest=(\d+)',line).group(1))
   result.append(packet)
 print(json.dumps({'tx_source':'sender journal','rx_source':'BS decoded uplink journal; not independent RTL decoding','pdus':result,'ignored_bl_ack_payloads':acks},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
