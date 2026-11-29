from pathlib import Path
import argparse,base64,json,subprocess
p=argparse.ArgumentParser(description='Local-only DGNA group 909001 experiment')
p.add_argument('action',choices=['status','assign','remove'])
p.add_argument('--dest',type=int,choices=[2501206,2503492],default=2501206)
p.add_argument('--name',default='LAB A')
p.add_argument('--mode',type=int,choices=[1,4],default=4)
p.add_argument('--wait-source',type=int,choices=[2501206,2503492])
p.add_argument('--facch',action='store_true',help='Assign over active LAB group call signalling; requires FACCH lab build')
a=p.parse_args()
if a.facch and (a.action!='assign' or not a.wait_source or a.dest==a.wait_source):
 p.error('--facch requires assign, --wait-source, and a different receiving --dest')
cmd=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','tetrabs-2','sudo','-n','/home/claude/tetra-dash-venv/bin/python','/home/claude/tetra-callsign-lab/20261128-01a220e2/dgna_remote.py']
if a.action!='status':
 req={'cmd':'dgna_lab','dest':a.dest,'name':a.name,'remove':a.action=='remove','mode':a.mode}
 if a.wait_source:req['wait_source']=a.wait_source
 if a.facch:req['facch']=True
 cmd.append(base64.b64encode(json.dumps(req).encode()).decode())
raise SystemExit(subprocess.run(cmd).returncode)
