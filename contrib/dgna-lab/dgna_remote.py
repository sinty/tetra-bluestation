import asyncio,base64,datetime,hashlib,json,re,shlex,subprocess,sys,tomllib
from pathlib import Path
from websockets.asyncio.client import connect
ROOT=Path('/home/claude/tetra-callsign-lab/20261128-01a220e2')

def preflight(facch=False):
 expected=(ROOT/'guard.nft').read_text()
 if hashlib.sha256(expected.encode()).hexdigest()!='c1f4dba8e95647f114b060f3322e6431869ad56fa96bc7acbd0958a75f9ffe58':
  raise RuntimeError('Unexpected isolation policy')
 actual=subprocess.check_output(['/usr/sbin/nft','list','table','inet','codex_callsign_lab'],text=True)
 def normalize(s):return re.sub(r'\s+','',re.sub(r'counter packets \d+ bytes \d+','counter',s))
 if normalize(actual)!=normalize(expected):raise RuntimeError('External firewall is not enforced')
 if 'brew' in tomllib.loads((ROOT/'offline.toml').read_text()):raise RuntimeError('Brew must be absent')
 pid=int(subprocess.check_output(['systemctl','show','bluestation-bs.service','-p','MainPID','--value'],text=True))
 if str(ROOT/'offline.toml').encode() not in Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0'):
  raise RuntimeError('BS is not using isolated configuration')
 if facch and hashlib.sha256(Path(f'/proc/{pid}/exe').read_bytes()).digest()!=hashlib.sha256((ROOT/'bluestation-bs-dgna-facch').read_bytes()).digest():
  raise RuntimeError('FACCH laboratory binary is not running')
conf={}
for line in open('/etc/tetra-lab.conf',encoding='utf-8'):
 line=line.strip()
 if not line or line.startswith('#') or '=' not in line:continue
 k,_,v=line.partition('=')
 parts=shlex.split(v,comments=True)
 conf[k.strip()]=parts[0] if parts else ''
auth='Basic '+base64.b64encode((conf['DASH_USER']+':'+conf['DASH_PASSWORD']).encode()).decode()
async def main():
 async with connect('ws://127.0.0.1:'+conf.get('DASH_HTTP_PORT','8088')+'/ws',additional_headers={'Authorization':auth}) as ws:
  s=json.loads(await asyncio.wait_for(ws.recv(),10))
  print(json.dumps({k:s.get(k) for k in ['station','backhaul','telemetry_link','control_link','subscribers']},ensure_ascii=False),flush=True)
  if len(sys.argv)<2:return
  req=json.loads(base64.b64decode(sys.argv[1]))
  print(json.dumps({'experiment_started_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'request':req},ensure_ascii=False),flush=True)
  if req.get('facch') and not s.get('dgna_facch_lab'):
   raise RuntimeError('FACCH-specific dashboard is not active; no request sent')
  if req['dest'] not in [2501206,2503492]:raise ValueError('lab radios only')
  preflight(bool(req.get('facch')))
  wait_source=req.pop('wait_source',None)
  if wait_source:
   wait_seconds=3600 if req.get('facch') else 300
   journal=await asyncio.create_subprocess_exec('journalctl','-u','bluestation-bs.service','-n','0','-f','-o','cat',stdout=asyncio.subprocess.PIPE)
   deadline=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=wait_seconds)
   print(json.dumps({'waiting_source':wait_source,'wait_seconds':wait_seconds,'until_utc':deadline.isoformat()},ensure_ascii=False),flush=True)
   print('WAITING_DSETUP source='+str(wait_source),flush=True)
   async def drain_snapshots():
    # Keep consuming broadcasts during a long wait so the dashboard cannot block.
    async for _ in ws:pass
   drainer=asyncio.create_task(drain_snapshots())
   async def wait_call():
    while True:
     line=(await journal.stdout.readline()).decode('utf-8','replace')
     if not line:raise RuntimeError('journal ended')
     if '-> DSetup' in line and 'calling_party_address_ssi: Some('+str(wait_source)+')' in line:
      print('CALL_DETECTED '+line.strip(),flush=True)
      await asyncio.sleep(2)
      return
   try:
    await asyncio.wait_for(wait_call(),wait_seconds)
   except asyncio.TimeoutError:
    print(json.dumps({'ok':False,'sent':False,'reason':f'No matching new D-SETUP within {wait_seconds} seconds'}),flush=True)
    raise SystemExit(3)
   finally:
    drainer.cancel()
    await asyncio.gather(drainer,return_exceptions=True)
    if journal.returncode is None:journal.terminate()
    await journal.wait()
  preflight(bool(req.get('facch')))
  await ws.send(json.dumps(req))
  async def receive():
   async for msg in ws:
    m=json.loads(msg)
    if m.get('type')=='dgna_lab_result':
     print(json.dumps(m,ensure_ascii=False),flush=True)
     if not m.get('ok'):raise RuntimeError('station rejected the request')
     if req.get('facch') and not str(m.get('detail','')).startswith('FACCH queued '):
      raise RuntimeError('Response does not confirm the FACCH dispatch path')
     return
  await asyncio.wait_for(receive(),15)
asyncio.run(main())
