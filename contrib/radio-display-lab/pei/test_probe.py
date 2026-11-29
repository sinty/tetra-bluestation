import unittest
from types import SimpleNamespace
from unittest.mock import patch
import probe


class Port:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.chunks = iter(())
        self.sent = []

    def write(self, payload):
        self.sent.append(payload)
        self.chunks = iter(next(self.replies))

    def flush(self):
        pass

    def read(self, count):
        return next(self.chunks, b'')


class ProbeTests(unittest.TestCase):
    def test_known_bootloader_is_rejected_before_opening_port(self):
        for description, vid, pid in [('Motorola Boot Loader', None, None), ('USB port', 0x0CAD, 0x9010)]:
            p = SimpleNamespace(device='COM69', description=description, vid=vid, pid=pid)
            with self.assertRaisesRegex(ValueError, 'no port was opened'):
                probe.refuse_bootloader('com69', [p])

    def test_fragmented_response_and_interleaved_notification(self):
        p = Port([[b'AT+CPBR=?\r\r\n+CPBR: (1-', b'1000),24,16\r\n', b'OK\r', b'\n+EVENT: 1\r\n']])
        r = probe.query(p, 'AT+CPBR=?')
        self.assertEqual(r['status'], 'OK')
        self.assertIn('(1-1000)', r['response'])

    def test_modifying_command_rejected_before_any_bytes_are_written(self):
        p = Port([])
        for command in ('AT+CPBW=1,"2501206",0,"TEST"', 'ATD2501206', 'ATZ', 'AT\rATD1'):
            with self.assertRaises(ValueError):
                probe.query(p, command)
        self.assertEqual(p.sent, [])

    def test_wrong_radio_stops_before_phonebook_queries(self):
        p = Port([[b'\r\nOK\r\n'], [b'MTP3250\r\nITSI: 901999902501206\r\nOK\r\n']])
        partial = []
        with self.assertRaisesRegex(ValueError, 'ITSI'):
            probe.collect(p, 2503492, partial)
        self.assertEqual(p.sent, [b'AT\r', b'ATI\r'])
        self.assertEqual(len(partial), 2)

    def test_non_motorola_device_stops_before_capability_queries(self):
        p = Port([[b'OK\r\n'], [b'Unrelated modem\r\nOK\r\n']])
        with self.assertRaisesRegex(ValueError, 'MTP3250'):
            probe.collect(p, 2503492)
        self.assertEqual(len(p.sent), 2)

    def test_expected_radio_allows_only_fixed_read_only_queries(self):
        replies = [[b'OK\r\n'], [b'MTP3250\r\nITSI: 901999902503492\r\nTEI: 123456\r\nOK\r\n']]
        replies += [[b'+CME ERROR: 4\r\n']] * 6
        p = Port(replies)
        result = probe.collect(p, 2503492)
        self.assertEqual(len(result), 8)
        self.assertEqual(p.sent, [(c + '\r').encode('ascii') for c in probe.COMMANDS])
        self.assertNotIn('123456', result[1]['response'])
        self.assertEqual(result[2]['status'], '+CME ERROR: 4')

    def test_timeout_stops_without_further_command(self):
        p = Port([[b'incomplete']])
        with patch('probe.time.monotonic', side_effect=[0, 0, 4]):
            with self.assertRaises(TimeoutError):
                probe.query(p, 'AT')
        self.assertEqual(p.sent, [b'AT\r'])


if __name__ == '__main__':
    unittest.main()
