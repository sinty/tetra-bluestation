"""Run reviewed lab controls through the existing SSH alias."""
import pathlib
import subprocess
import sys

action=sys.argv[1] if len(sys.argv)>1 else 'status'
if action not in ('prepare','isolate','status','candidate','candidate_v2','candidate_dgna','neutral_panel','dgna_panel','restore','prepare_facch','build_facch','candidate_facch','dgna_facch_panel','fix_facch_affiliation'):
    raise SystemExit('Expected a lab action: status, isolate, candidate_dgna, neutral_panel, dgna_panel, prepare_facch, build_facch, candidate_facch, dgna_facch_panel; restore reconnects BrandMeister')
script={'prepare_facch':'prepare_facch_remote.py','fix_facch_affiliation':'fix_facch_affiliation_remote.py'}.get(action,'remote_guard.py')
code=pathlib.Path(__file__).with_name(script).read_bytes()
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','tetrabs-2',
                       'sudo','-n','python3','-',action],input=code)
raise SystemExit(result.returncode)
