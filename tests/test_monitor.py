import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from server import SpeedTest, CodexUsage, eink_page, parse_cpu, parse_memory, parse_network, parse_processes


class MetricsTests(unittest.TestCase):
    def test_cpu_unavailable_is_not_zero(self):
        self.assertIsNone(parse_cpu(''))
        self.assertEqual(parse_cpu('CPU usage: 10.5% user, 4.5% sys, 85.0% idle'), 15)

    def test_memory_counts_compressed_physical_pages(self):
        output = 'Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages active: 10.\nPages wired down: 20.\nPages occupied by compressor: 5.\nPages inactive: 40.'
        mem = parse_memory(output, 16384 * 100)
        self.assertEqual(mem['percent'], 35)
        self.assertEqual(mem['compressed'], 81920)
        self.assertIsNone(parse_memory(output, 0))

    def test_network_ignores_duplicate_ip_rows(self):
        output = 'Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll\nen0 1500 <Link#4> aa:bb 10 0 1000 20 0 2000 0\nen0 1500 192.168 192.168.1.2 10 - 1000 20 - 2000 -\nlo0 16384 <Link#1> lo 1 0 100 1 0 100 0'
        self.assertEqual(parse_network(output), {'en0': (1000, 2000)})

    def test_process_names_are_not_command_arguments(self):
        result = parse_processes('12 150.5 1024 /Applications/Example App.app/Contents/MacOS/Example App\n13 2.0 2048 /bin/test')
        self.assertEqual(result[0]['name'], 'Example App')
        self.assertEqual(result[0]['memory'], 1048576)

    def test_codex_repeated_snapshots_and_midnight(self):
        today = dt.datetime.now().astimezone().date()
        yesterday = today - dt.timedelta(days=1)
        def event(day, total, limits=None):
            return {'timestamp': f'{day}T12:00:00', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'total_tokens': total}}, 'rate_limits': limits}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rollout.jsonl'
            events = [event(yesterday, 100), event(today, 140), event(today, 140), event(today, 200, {'primary': {'used_percent': 20, 'resets_at': 123, 'secret': 'excluded'}})]
            path.write_text('\n'.join(json.dumps(e) for e in events) + '\ninvalid "token_count"\n')
            usage = CodexUsage.parse_file(path, today)
            self.assertEqual(usage['tokens'], 100)
            self.assertEqual(usage['events'], 2)
            self.assertNotIn('secret', usage['limits']['primary'])

    def test_speed_test_is_explicit_and_handles_failure(self):
        speed = SpeedTest()
        self.assertEqual(speed.read()['state'], 'idle')
        with patch('server.urlopen', side_effect=OSError('offline')):
            speed.run()
        self.assertEqual(speed.read()['state'], 'error')
        self.assertNotIn('offline', speed.read()['error'])

    def test_speed_test_records_transfer_results(self):
        speed = SpeedTest()
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.side_effect = [b'', bytes(10000), b'']
        with patch('server.urlopen', return_value=response):
            speed.run()
        result = speed.read()
        self.assertEqual(result['state'], 'done')
        self.assertGreater(result['download_mbps'], 0)
        self.assertGreater(result['upload_mbps'], 0)

    def test_eink_is_no_js_and_escapes_process_names(self):
        page = eink_page({'timestamp': 123, 'processes': [{'name': '<script>alert(1)</script>', 'cpu': 2, 'memory': 1000}]}, 60)
        self.assertNotIn('<script>', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertIn('http-equiv="refresh" content="60"', page)
        self.assertNotIn('http-equiv="refresh"', eink_page({'timestamp': 123}, 0))


if __name__ == '__main__':
    unittest.main()
