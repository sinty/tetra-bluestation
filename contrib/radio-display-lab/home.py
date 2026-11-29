"""Repeat the Home Mode Display control on the existing isolated radio lab."""
import argparse
import shlex
import subprocess
p=argparse.ArgumentParser()
p.add_argument('text',nargs='?',default='IDLE TL')
p.add_argument('--layout',choices=['sdstl','raw','simple'],default='sdstl')
p.add_argument('--clear',action='store_true')
a=p.parse_args()
text=' ' if a.clear else a.text
if not text:raise SystemExit('Use --clear to clear the test text')
remote=['/home/claude/tetra-dash-venv/bin/python','/home/claude/tetra-dash/dashcli.py',
        'home','--pid','220','--layout',a.layout,text]
# OpenSSH joins arguments into a remote shell command; quote every remote argument.
command=' '.join(shlex.quote(x) for x in remote)
raise SystemExit(subprocess.run(['ssh','-o','ConnectTimeout=8','tetrabs-2',command]).returncode)
