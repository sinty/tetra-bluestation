"""Offline receive-only TETRA CCH decoder for the lab's RTL-SDR IQ recordings.
Outputs only CRC-verified physical control blocks. No network or radio transmit.
"""
import argparse,json,math
from pathlib import Path
import numpy as np
from scipy.signal import resample_poly,lfilter,find_peaks

FS=2048000;SPS=8;RATE=18000
N=np.array([1,1,0,1,0,0,0,0,1,1,1,0,1,0,0,1,1,1,0,1,0,0],dtype=np.int16)
P=np.array([0,1,1,1,1,0,1,0,0,1,0,0,0,0,1,1,0,1,1,1,1,0],dtype=np.int16)
Y=np.array([1,1,0,0,0,0,0,1,1,0,0,1,1,1,0,0,1,1,1,0,1,0,0,1,1,1,0,0,0,0,0,1,1,0,0,1,1,1],dtype=np.int16)
def rrc():
 t=np.arange(-32,33)/SPS; h=np.empty(len(t))
 for i,x in enumerate(t):
  if abs(x)<1e-9:h[i]=1-.35+4*.35/np.pi
  elif abs(abs(4*.35*x)-1)<1e-9:h[i]=.35/np.sqrt(2)*((1+2/np.pi)*np.sin(np.pi/(4*.35))+(1-2/np.pi)*np.cos(np.pi/(4*.35)))
  else:h[i]=(np.sin(np.pi*x*(1-.35))+4*.35*x*np.cos(np.pi*x*(1+.35)))/(np.pi*x*(1-(4*.35*x)**2))
 return h/np.sqrt(np.sum(h*h))
RRC=rrc()
def scrambler(code,n):
 result=np.empty(n,dtype=np.uint8)
 shifts=[0,6,9,10,16,20,21,22,24,25,27,28,30,31]
 for i in range(n):
  v=0
  for j in shifts:v^=code>>j
  v&=1;result[i]=v;code=(code>>1)|(v<<31)
 return result
def cch_decode(coded,a,n1,code):
 coded=np.asarray(coded)
 if not len(coded):return [],[]
 nb,k=coded.shape;steps=(k*2)//3
 soft=coded.astype(np.float32)*2-1 if coded.dtype==np.uint8 else coded.astype(np.float32)
 descr=soft*(1-2*scrambler(code,k).astype(np.float32))[None,:]
 idx=(a*np.arange(1,k+1))%k
 punct=descr[:,idx]
 mother=np.zeros((nb,steps*4),dtype=np.float32)
 j=np.arange(1,k+1);at=8*((j-1)//3)+np.array([0,1,2,5])[j-3*((j-1)//3)]-1
 mother[:,at]=punct
 mother=mother.reshape(nb,steps,4)
 states=np.arange(16,dtype=np.uint8)
 prev0=states>>1;prev1=prev0|8;bit=states&1
 def expected(prev):
  d0=prev&1;d1=(prev>>1)&1;d2=(prev>>2)&1;d3=(prev>>3)&1
  return np.stack([bit^d0^d3,bit^d1^d2^d3,bit^d0^d1^d3,bit^d0^d2^d3],axis=1)
 e0=expected(prev0).astype(np.float32)*2-1;e1=expected(prev1).astype(np.float32)*2-1
 metric=np.full((nb,16),20000,dtype=np.float32);metric[:,0]=0
 decisions=np.empty((steps,nb,16),dtype=np.uint8)
 rows=np.arange(nb)
 for i in range(steps):
  r=mother[:,i,None,:]
  cost0=-np.sum(r*e0[None,:,:],axis=2)
  cost1=-np.sum(r*e1[None,:,:],axis=2)
  m0=metric[:,prev0]+cost0;m1=metric[:,prev1]+cost1
  choose=m1<m0;decisions[i]=choose;metric=np.minimum(m0,m1)
 out=np.empty((nb,steps),dtype=np.uint8);state=np.zeros(nb,dtype=np.uint8)
 for i in range(steps-1,-1,-1):
  out[:,i]=state&1
  state=(state>>1)|(decisions[i,rows,state]<<3)
 crc=np.full(nb,65535,dtype=np.uint32)
 for i in range(n1+16):
  feedback=((crc>>15)^out[:,i])&1
  crc=((crc<<1)&65535)^(feedback*0x1021)
 good=np.flatnonzero(crc==0x1d0f)
 return good,[(out[i,:n1],float(metric[i,0])) for i in good]
def sampled(x,phase,ppm,limit=None):
 step=SPS*(1+ppm*1e-6)
 n=int((len(x)-phase-2)/step)
 if limit:n=min(n,limit)
 loc=phase+np.arange(n)*step;i=loc.astype(np.int64);f=loc-i
 return x[i]*(1-f)+x[i+1]*f
def timing_quality(x,ph,ppm):
 s=sampled(x,ph,ppm,45000);d=s[1:]*np.conj(s[:-1])
 weights=np.abs(d)
 return float(abs(np.sum(weights*np.exp(4j*np.angle(d))))/(np.sum(weights)+1e-20))
def bitstream(s,sign=1,rotation=0):
 d=s[1:]*np.conj(s[:-1])
 weights=np.abs(d)
 phase=(np.angle(np.sum(weights*np.exp(4j*np.angle(d))))-np.pi)/4
 angle=sign*(np.angle(d)-phase)+rotation*np.pi/2
 q=(np.floor((angle+2*np.pi)/(np.pi/2)).astype(np.int64))%4
 # Actual modulator: +pi/4=00, +3pi/4=01, -3pi/4=11, -pi/4=10.
 return np.array([[0,0],[0,1],[1,1],[1,0]],dtype=np.uint8)[q].reshape(-1)
def locate(bits,seq,offset):
 c=np.correlate(bits.astype(np.int16)*2-1,seq*2-1,mode='valid')
 hits,_=find_peaks(c,height=len(seq)-(8 if len(seq)==22 else 4),distance=40)
 starts=hits-offset
 mask=(starts>=0)&(starts+510<len(bits))&((starts%2)==0)
 return starts[mask],c[hits[mask]]
def refine_burst(x,phase,ppm,start,seq,train_bit_offset,sign):
 step=SPS*(1+ppm*1e-6)
 symbols=start/2+np.arange(256)
 known=(2*seq[0::2]+seq[1::2]).astype(int)
 expected=np.array([1,3,-1,-3])[known]*np.pi/4
 lo=train_bit_offset//2
 best=None
 for delta in np.arange(-2,2.01,.25):
  loc=phase+symbols*step+delta
  indices=np.clip(loc.astype(np.int64),0,len(x)-2);fraction=loc-indices
  samples=x[indices]*(1-fraction)+x[indices+1]*fraction
  d=samples[1:]*np.conj(samples[:-1])
  angles=sign*np.angle(d);weights=np.abs(d[lo:lo+len(expected)])
  estimate=np.sum(weights*np.exp(1j*(angles[lo:lo+len(expected)]-expected)))
  quality=abs(estimate)/(np.sum(weights)+1e-20)
  if best is None or quality>best[0]:
   correction=np.angle(estimate)
   q=(np.floor((angles-correction+2*np.pi)/(np.pi/2)).astype(int))%4
   bits=np.array([[0,0],[0,1],[1,1],[1,0]],dtype=np.uint8)[q].reshape(-1)
   corrected=angles-correction
   confidence=np.minimum(np.abs(d)/(np.median(np.abs(d))+1e-20),2)
   soft=np.stack([-np.sin(corrected),-np.cos(corrected)],axis=1)*confidence[:,None]
   best=(quality,bits,delta,soft.reshape(-1),float(correction))
 return best
def process(path,offset,seconds,scramble,force_cfo=None):
 raw=np.fromfile(path,dtype=np.uint8,offset=int(offset*FS*2),count=int(seconds*FS*2)).astype(np.float32)
 z=(raw[0::2]-127.5)+1j*(raw[1::2]-127.5)
 nfft=65536;power=np.zeros(nfft)
 for i in range(min(12,len(z)//nfft)):
  power+=np.abs(np.fft.fftshift(np.fft.fft(z[i*nfft:(i+1)*nfft]*np.hanning(nfft))))**2
 f=np.fft.fftshift(np.fft.fftfreq(nfft,1/FS))
 meta=json.loads(Path(str(path)+'.json').read_text(encoding='utf-8'))
 expected_offset=439000000-meta['center_hz']
 sel=np.abs(f-expected_offset)<18000
 p=power[sel]-np.median(power[sel]);p=np.maximum(p,0)
 freq=float(np.sum(f[sel]*p)/np.sum(p))
 if force_cfo is not None:freq=force_cfo
 z=z*np.exp(-2j*np.pi*freq*np.arange(len(z))/FS)
 x=lfilter(RRC,1,resample_poly(z,9,128))
 best=(-2,0,0)
 for ppm in np.arange(-50,50.1,5):
  for ph in np.arange(0,SPS,.5):
   quality=timing_quality(x,ph,ppm)
   if quality>best[0]:best=(quality,ph,ppm)
 quality,ph,ppm=best
 for dp in [.1,.025]:
  best=(quality,ph,ppm)
  for p1 in ph+np.arange(-2,3)*dp:
   for p2 in ppm+np.arange(-2,3)*dp*4:
    q=timing_quality(x,p1,p2)
    if q>best[0]:best=(q,p1,p2)
  quality,ph,ppm=best
 s=sampled(x,ph,ppm)
 selected=None
 for sign in [1,-1]:
  for rotation in range(4):
   bits=bitstream(s,sign,rotation)
   ns,nc=locate(bits,N,244);ps,pc=locate(bits,P,244);ys,yc=locate(bits,Y,214)
   score=np.sum(nc>=22)+np.sum(pc>=22)+4*np.sum(yc>=38)
   if selected is None or score>selected[0]:selected=(score,bits,ns,ps,ys,sign,rotation)
 score,bits,ns,ps,ys,sign,rotation=selected
 blocks=[];burst_cache={}
 for kind,starts,half,k,a,n1,code in [('SchF',ns,0,432,103,268,scramble),('Stch1',ps,1,216,101,124,scramble),('Stch2',ps,2,216,101,124,scramble),('Bsch',ys,3,120,11,60,3),('SyncSch',ys,2,216,101,124,scramble)]:
  if not len(starts):continue
  data=[]
  for start in starts:
   key=('Y' if kind in ['Bsch','SyncSch'] else 'N' if kind=='SchF' else 'P',int(start))
   if key not in burst_cache:
    seq=Y if key[0]=='Y' else N if key[0]=='N' else P
    burst_cache[key]=refine_burst(x,ph,ppm,start,seq,214 if key[0]=='Y' else 244,sign)
   training_quality,burst,phase_delta,burst_soft,phase_correction=burst_cache[key]
   data.append(np.r_[burst_soft[14:230],burst_soft[282:498]] if half==0 else burst_soft[14:230] if half==1 else burst_soft[282:498] if half==2 else burst_soft[94:214])
  good,decoded=cch_decode(data,a,n1,code)
  for i,(plain,cost) in zip(good,decoded):
   blocks.append({'channel':kind,'seconds':offset+(float(starts[i])/2)/RATE,'viterbi_metric':cost,'bits':''.join(map(str,plain))})
 residuals=[v[4]*RATE/(2*np.pi) for k,v in burst_cache.items() if k[0]=='Y' and v[0]>.9]
 stats={'offset_seconds':offset,'cfo_hz':freq,'training_residual_hz':float(np.median(residuals)) if residuals else None,'timing_phase':ph,'timing_ppm':ppm,'quality':quality,'train_score':int(score),'sign':sign,'rotation':rotation,'normal':len(ns),'split':len(ps),'sync':len(ys),'crc_valid_blocks':len(blocks)}
 return stats,blocks
def selftest():
 # Independent convolutional encoding of a deterministic block verifies the decoder.
 n1=268;rng=np.random.default_rng(42);data=rng.integers(0,2,n1,dtype=np.uint8)
 crc=65535
 for bit in data:
  fb=((crc>>15)^int(bit))&1;crc=((crc<<1)&65535)^(fb*0x1021)
 check=crc^65535
 body=np.r_[data,np.array([(check>>(15-i))&1 for i in range(16)],dtype=np.uint8),np.zeros(4,dtype=np.uint8)]
 state=0;mother=[]
 for b in body:
  d0=state&1;d1=(state>>1)&1;d2=(state>>2)&1;d3=(state>>3)&1
  mother.extend([b^d0^d3,b^d1^d2^d3,b^d0^d1^d3,b^d0^d2^d3])
  state=int(b)|((state&7)<<1)
 j=np.arange(1,433);at=8*((j-1)//3)+np.array([0,1,2,5])[j-3*((j-1)//3)]-1
 punct=np.array(mother,dtype=np.uint8)[at]
 inter=np.empty(432,dtype=np.uint8);inter[(103*np.arange(1,433))%432]=punct
 coded=inter^scrambler(3781627655,432)
 good,out=cch_decode([coded],103,268,3781627655)
 assert len(good)==1 and np.array_equal(out[0][0],data)
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('input');p.add_argument('--offset',type=float,default=0);p.add_argument('--seconds',type=float,default=4);p.add_argument('--chunk',type=float,default=4);p.add_argument('--cfo',type=float);p.add_argument('--output',required=True)
 a=p.parse_args();selftest()
 allstats=[];allblocks=[];offset=a.offset
 while offset<a.offset+a.seconds-.01:
  stats,blocks=process(a.input,offset,min(a.chunk,a.offset+a.seconds-offset),3781627655,a.cfo)
  allstats.append(stats);allblocks.extend(blocks);print(json.dumps(stats),flush=True)
  Path(a.output).write_text(json.dumps({'stats':allstats,'blocks':allblocks},indent=2),encoding='utf-8')
  offset+=a.chunk
