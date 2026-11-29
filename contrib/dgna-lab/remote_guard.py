"""Reversible local-only TETRA experiment, executed on tetrabs-2 as root."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import tomllib

ROOT = Path('/home/claude/tetra-callsign-lab/20261128-01a220e2')
SERVICE = 'bluestation-bs.service'
ORIGINAL = Path('/home/claude/src/tetra-bluestation/hamcell.toml')
BINARY = ORIGINAL.parent / 'target/release/bluestation-bs'
DROPIN = Path('/etc/systemd/system/bluestation-bs.service.d/90-codex-callsign-lab.conf')
DASH_DROPIN = Path('/etc/systemd/system/tetra-dash.service.d/90-codex-callsign-lab.conf')
NFT = '/usr/sbin/nft'
TABLE = 'codex_callsign_lab'

def run(*args, check=True, **kwargs):
    return subprocess.run(args, check=check, text=True, capture_output=True, **kwargs)

def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def table_exists():
    return run(NFT, 'list', 'table', 'inet', TABLE, check=False).returncode == 0

def status():
    props = run('systemctl', 'show', SERVICE, '-p', 'MainPID', '-p', 'ActiveState', '-p', 'NRestarts', '-p', 'ExecMainStartTimestamp').stdout
    pid = re.search(r'^MainPID=(\d+)$', props, re.M).group(1)
    cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode() if pid != '0' else ''
    sockets = [line for line in run('ss', '-ntpH').stdout.splitlines() if f'pid={pid},' in line]
    result = {'service':props.strip().splitlines(), 'cmdline':cmdline, 'sockets':sockets,
              'guard_installed':DROPIN.exists(), 'firewall_installed':table_exists()}
    if pid != '0':
        result['running_sha256'] = digest(Path(f'/proc/{pid}/exe'))
    if (ROOT/'offline.toml').exists():
        result['offline_has_brew'] = 'brew' in tomllib.loads((ROOT/'offline.toml').read_text())
    if table_exists():
        result['firewall'] = run(NFT, 'list', 'table', 'inet', TABLE).stdout
    return result

def prepare():
    if (ROOT/'manifest.json').exists():
        return {'prepared':True, 'root':str(ROOT), 'existing_checkpoint':True}
    if DROPIN.exists() or table_exists():
        raise RuntimeError('Unexpected existing isolation; inspect before proceeding')
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(ROOT, 0o700)
    with tarfile.open(ROOT/'before-lab.tar.gz', 'w:gz') as archive:
        for p in [BINARY, ORIGINAL, Path('/etc/tetra-lab.conf')]:
            archive.add(p, arcname=str(p).lstrip('/'), recursive=False)
        for p in [Path('/etc/systemd/system/bluestation-bs.service'), *DROPIN.parent.glob('*.conf')]:
            archive.add(p, arcname=str(p).lstrip('/'), recursive=False)
    original_text = ORIGINAL.read_text()
    # Keep all other original text, including TOML layout and SDR settings.
    pieces = re.split(r'(?m)^(?=\[)', original_text)
    clean = []
    for piece in pieces:
        match = re.match(r'\[\[?([^\]\n]+)', piece)
        section = match.group(1).strip() if match else ''
        if section == 'brew' or section.startswith('brew.'):
            continue
        clean.append(piece)
    offline = ''.join(clean)
    a, b = tomllib.loads(original_text), tomllib.loads(offline)
    a.pop('brew', None)
    assert a == b and 'brew' not in b
    (ROOT/'offline.toml').write_text(offline)
    os.chmod(ROOT/'offline.toml', 0o600)
    nft = '''table inet codex_callsign_lab {
  chain output {
    type filter hook output priority -20; policy accept;
    oifname "lo" accept
    ip daddr { 10.1.1.0/24, 192.168.2.0/24 } accept
    ip daddr 255.255.255.255 udp sport 68 udp dport 67 accept
    counter drop comment "No external egress during TETRA callsign experiment"
  }
}
'''
    (ROOT/'guard.nft').write_text(nft)
    run(NFT, '-c', '-f', str(ROOT/'guard.nft'))
    manifest = {'original_config_sha256':digest(ORIGINAL), 'original_binary_sha256':digest(BINARY),
                'offline_config_sha256':digest(ROOT/'offline.toml'), 'backup_sha256':digest(ROOT/'before-lab.tar.gz'),
                'brew_endpoint':{k:v for k,v in tomllib.loads(original_text)['brew'].items() if k in ('host','port')}}
    (ROOT/'manifest.json').write_text(json.dumps(manifest,indent=2))
    for p in [ROOT, *ROOT.iterdir()]:
        shutil.chown(p, user='claude', group='claude')
    os.sync()
    return {'prepared':True, **manifest, 'root':str(ROOT)}

def install_override(binary):
    assert (ROOT/'manifest.json').exists()
    assert 'brew' not in tomllib.loads((ROOT/'offline.toml').read_text())
    assert binary.is_file()
    DROPIN.write_text('[Service]\nExecStart=\nExecStart='+str(binary)+' '+str(ROOT/'offline.toml')+'\nExecStartPost=\n')
    os.sync()
    run('systemctl', 'daemon-reload')

def isolate():
    prepare()
    if not table_exists():
        run(NFT, '-f', str(ROOT/'guard.nft'))
    # Firewall is active before stopping the existing Brew connection.
    install_override(BINARY)
    run('systemctl', 'restart', SERVICE, timeout=300)
    time.sleep(3)
    result = status()
    assert result['guard_installed'] and result['firewall_installed']
    assert str(ROOT/'offline.toml') in result['cmdline']
    assert not result['offline_has_brew']
    # Positive enforcement test: the previous public Brew endpoint must be blocked.
    public_ip = '94.242.246.197'
    try:
        with socket.create_connection((public_ip,443), timeout=2):
            raise RuntimeError('ISOLATION FAILED: public TCP connection succeeded')
    except (TimeoutError, OSError):
        result['public_connection_blocked'] = True
    (ROOT/'isolation-result.json').write_text(json.dumps(result,indent=2))
    return result

def candidate(version=1):
    assert table_exists() and DROPIN.exists(), 'Isolation must be active first'
    artifact = ROOT/({1:'bluestation-bs-tpi',2:'bluestation-bs-tpi-v2',3:'bluestation-bs-dgna',4:'bluestation-bs-dgna-facch'}[version])
    assert artifact.is_file()
    # Keep the canonical process name expected by the station's existing helpers.
    new = ROOT/'candidate'/'bluestation-bs'
    new.parent.mkdir(exist_ok=True)
    staged=new.with_name('bluestation-bs.new')
    shutil.copy2(artifact,staged)
    os.replace(staged,new)
    shutil.chown(new.parent,user='claude',group='claude')
    shutil.chown(new,user='claude',group='claude')
    assert digest(new)==digest(artifact)
    assert new.is_file()
    assert b'SetTalkerName' in new.read_bytes()
    if version>=3:
        assert b'DgnaLab' in new.read_bytes()
    if version==4:
        assert b'DgnaLabFacch' in new.read_bytes()
    expected=digest(new)
    try:
        install_override(new)
        run('systemctl', 'restart', SERVICE, timeout=300)
        time.sleep(5)
        result = status()
        assert str(ROOT/'offline.toml') in result['cmdline'] and result['firewall_installed']
        assert result.get('running_sha256')==expected
        return result
    except BaseException:
        # Fallback remains offline: never reconnect Brew after a failed experiment.
        install_override(BINARY)
        run('systemctl','restart',SERVICE,timeout=300)
        raise

def neutral_panel():
    assert table_exists() and DROPIN.exists(), 'Isolation must be active first'
    # Use a separate config; keep the operator's original file untouched.
    config=ROOT/'dashboard.conf'
    text=config.read_text() if config.exists() else Path('/etc/tetra-lab.conf').read_text()
    for key in ('TALKER_NAMES','HOME_DISPLAY'):
        text=re.sub(r'(?m)^'+key+r'=.*$',key+'="0"',text)
    config=ROOT/'dashboard.conf'
    config.write_text(text)
    os.chmod(config,0o600)
    shutil.chown(config,user='claude',group='claude')
    DASH_DROPIN.parent.mkdir(exist_ok=True)
    DASH_DROPIN.write_text('[Service]\nEnvironment=TETRA_LAB_CONF='+str(config)+'\n')
    os.sync()
    run('systemctl','daemon-reload')
    run('systemctl','restart','tetra-dash.service',timeout=60)
    return {'automatic_talker_names':False,'automatic_home_display':False,'original_panel_config_unchanged':True}

def build_facch():
    assert (ROOT/'source-dgna-facch').is_dir()
    result=run('runuser','-u','claude','--','bash',str(ROOT/'build-facch-remote.sh'),check=False,timeout=1200)
    if result.returncode:
        raise RuntimeError('FACCH build failed: '+result.stdout[-2500:]+result.stderr[-500:])
    return {'build_exit':0,'log':str(ROOT/'build-facch.log'),'binary_sha256':digest(ROOT/'bluestation-bs-dgna-facch'),'tail':result.stdout[-1800:]}

def dgna_panel(facch=False):
    assert table_exists() and DROPIN.exists(), 'Isolation must be active first'
    assert 'brew' not in tomllib.loads((ROOT/'offline.toml').read_text())
    script=ROOT/('tetra_dash_dgna_facch.py' if facch else 'tetra_dash_dgna.py')
    assert script.is_file()
    compile(script.read_text(),str(script),'exec')
    config=ROOT/'dashboard.conf'
    assert config.is_file()
    DASH_DROPIN.write_text('[Service]\nEnvironment=TETRA_LAB_CONF='+str(config)+'\nExecStart=\nExecStart=/home/claude/tetra-dash-venv/bin/python '+str(script)+'\n')
    os.sync()
    run('systemctl','daemon-reload')
    run('systemctl','restart','tetra-dash.service',timeout=60)
    return {'dgna_panel':True,'facch_api':facch,'original_dashboard_unchanged':True}

def restore():
    # Explicit operator action only: this reconnects BrandMeister.
    manifest=json.loads((ROOT/'manifest.json').read_text())
    assert digest(ORIGINAL)==manifest['original_config_sha256']
    assert digest(BINARY)==manifest['original_binary_sha256']
    run('systemctl','stop',SERVICE,timeout=300)
    if DROPIN.exists(): DROPIN.unlink()
    if DASH_DROPIN.exists(): DASH_DROPIN.unlink()
    os.sync()
    run('systemctl','daemon-reload')
    run('systemctl','restart','tetra-dash.service',timeout=60)
    if table_exists(): run(NFT,'delete','table','inet',TABLE)
    run('systemctl','start',SERVICE,timeout=300)
    return status()

actions={'prepare':prepare,'isolate':isolate,'status':status,'candidate':candidate,'candidate_v2':lambda:candidate(2),'candidate_dgna':lambda:candidate(3),'neutral_panel':neutral_panel,'dgna_panel':dgna_panel,'restore':restore,'build_facch':build_facch,'candidate_facch':lambda:candidate(4),'dgna_facch_panel':lambda:dgna_panel(True)}
if __name__=='__main__':
    print(json.dumps(actions[sys.argv[1]](),indent=2))
