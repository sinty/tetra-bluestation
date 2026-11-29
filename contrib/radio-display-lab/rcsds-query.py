"""Preview, or explicitly send, one local-only Remote Control capability query."""
import argparse
from pathlib import Path
import subprocess
import sys

PAYLOAD = bytes.fromhex('e000010141542b4d43444e544e3d3f0d')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--send', action='store_true', help='Send once over isolated tetrabs-2')
    args = parser.parse_args()
    print(f'2501206 -> 2503492, PID 224, {len(PAYLOAD) * 8} bits: {PAYLOAD.hex()}', flush=True)
    print('AT+MCDNTN=? + CR; no text DCS before application tag 01.', flush=True)
    if not args.send:
        print('Preview only. Use --send after checking radio availability and isolation.')
        return 0
    remote = Path(__file__).with_name('rcsds_query_remote.py').read_bytes()
    return subprocess.run([
        'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'tetrabs-2',
        'sudo', '-n', '/home/claude/tetra-dash-venv/bin/python', '-'
    ], input=remote).returncode


if __name__ == '__main__':
    sys.exit(main())
