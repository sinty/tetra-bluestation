"""Read-only MTP3250 PEI capability probe. No contact or radio settings writes."""
import argparse
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import re
import sys
import time

COMMANDS = ('AT', 'ATI', 'AT+CPBR=?', 'AT+CPBW=?',
            'AT+CPBS?', 'AT+CPBS=?', 'AT+CSCS?', 'AT+CSCS=?')
TERMINAL = re.compile(rb'(?:^|[\r\n])(OK|ERROR|\+CM[ES]_? ?ERROR:[^\r\n]*)(?:\r\n|\n|\r(?!$))')
LAB_ISSIS = (2501206, 2503492)


def serial_module(library=None):
    if library:
        candidate = Path(library).expanduser().resolve()
        if not (candidate / 'serial' / '__init__.py').is_file():
            raise ValueError('--serial-library must contain serial/__init__.py')
        sys.path.insert(0, str(candidate))
    try:
        return importlib.import_module('serial')
    except ModuleNotFoundError:
        cached = (Path.home() / 'Documents/ArduinoData/packages/esp8266/hardware/'
                  'esp8266/3.1.1/tools/pyserial')
        if not (cached / 'serial' / '__init__.py').is_file():
            raise RuntimeError('pyserial is unavailable; specify an existing copy with --serial-library')
        sys.path.insert(0, str(cached))
        return importlib.import_module('serial')


def query(port, command, timeout=3.0):
    if command not in COMMANDS:
        raise ValueError('Only the fixed read-only command list is permitted')
    port.write((command + '\r').encode('ascii'))
    port.flush()
    raw = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        chunk = port.read(256)
        if chunk:
            raw.extend(chunk)
            if len(raw) > 32768:
                raise RuntimeError('Oversized PEI response; no further commands sent')
            match = TERMINAL.search(raw)
            if match:
                text = raw.decode('ascii', errors='replace')
                # The radio's equipment identity is not needed in this report.
                text = re.sub(r'(?im)^.*\b(?:TEI|IMEI|Serial Number)\b[^\r\n]*',
                              '[equipment identifier omitted]', text)
                return {'command': command, 'status': match.group(1).decode('ascii'),
                        'response': text}
    raise TimeoutError(f'{command}: no complete response; no further commands sent')


def identify(reply, expected):
    if reply['status'] != 'OK' or 'MTP3250' not in reply['response'].upper():
        raise ValueError('ATI did not identify an MTP3250; probe stopped')
    match = re.search(r'(?im)\bITSI\s*[:=]\s*([0-9]{15,16})\b', reply['response'])
    if not match or int(match.group(1)[-8:]) != expected:
        raise ValueError('ATI ITSI does not match --expect-issi; probe stopped')


def refuse_bootloader(port_name, ports):
    for port in ports:
        if port.device.casefold() != port_name.casefold():
            continue
        description = (port.description or '').casefold()
        if 'boot loader' in description or 'bootloader' in description or (port.vid, port.pid) == (0x0CAD, 0x9010):
            raise ValueError('Boot Loader is not a PEI port; no port was opened and no AT commands were sent')


def collect(port, expected, replies=None):
    if replies is None:
        replies = []
    first = query(port, 'AT')
    replies.append(first)
    if first['status'] != 'OK':
        raise ValueError('AT was not acknowledged; probe stopped')
    identity = query(port, 'ATI')
    replies.append(identity)
    identify(identity, expected)
    for command in COMMANDS[2:]:
        replies.append(query(port, command))
    return replies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list', action='store_true', help='List ports without opening them')
    parser.add_argument('--port', help='Explicit PEI port, e.g. COM76 or /dev/cu.usbmodem...')
    parser.add_argument('--expect-issi', type=int, choices=LAB_ISSIS)
    parser.add_argument('--baud', type=int, default=9600)
    parser.add_argument('--flow', choices=('rtscts', 'none'), default='rtscts')
    parser.add_argument('--serial-library', help='Existing directory containing the serial package')
    parser.add_argument('--output', type=Path, help='New local JSON file; existing files are never overwritten')
    args = parser.parse_args()
    if not args.list and (not args.port or args.expect_issi is None):
        parser.error('Use --list or provide both --port and --expect-issi')
    if args.baud <= 0:
        parser.error('--baud must be positive')
    serial = serial_module(args.serial_library)
    list_ports = importlib.import_module('serial.tools.list_ports')
    if args.list:
        ports = [{'port': p.device, 'description': p.description,
                  'vid': p.vid, 'pid': p.pid} for p in list_ports.comports()]
        print(json.dumps(ports, ensure_ascii=False, indent=2))
        return 0
    started = datetime.now(timezone.utc)
    output = args.output or Path(f'pei-{args.expect_issi}-{started:%Y%m%dT%H%M%S%fZ}.json')
    if output.exists():
        parser.error(f'Refusing to overwrite {output}')
    if not output.parent.exists():
        parser.error('Output parent directory must already exist')
    report = {'started_utc': started.isoformat(), 'port': args.port,
              'expected_issi': args.expect_issi, 'baud': args.baud,
              'flow': args.flow, 'read_only': True, 'results': []}
    result = 0
    try:
        refuse_bootloader(args.port, list_ports.comports())
        # Opening is explicit; the program never scans or probes unrelated ports.
        with serial.Serial(args.port, args.baud, bytesize=8, parity='N', stopbits=1,
                           timeout=0.1, write_timeout=2, rtscts=args.flow == 'rtscts') as port:
            collect(port, args.expect_issi, report['results'])
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        report['error'] = str(exc)
        result = 2
    with output.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    for reply in report['results']:
        print(f"{reply['command']}: {reply['status']}")
    if 'error' in report:
        print(report['error'], file=sys.stderr)
    print(f'Report: {output.resolve()}')
    return result


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ImportError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
