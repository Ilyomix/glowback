"""AOC protocol and lifecycle regression tests; no Windows APIs or hardware required."""
import ast
import ctypes
import ctypes.wintypes as wt
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "glowback.py").read_text(encoding="utf-8")
# Check the complete application without importing its Windows-only startup.
compile(SOURCE, "glowback.py", "exec")
TREE = ast.parse(SOURCE)
NAMES = {"_AocSetup", "AocWinUSBDevice", "Lamp", "lamp_uv", "edge_point",
         "_norm", "wanted", "open_devices"}
NODES = [node for node in TREE.body
         if (isinstance(node, (ast.FunctionDef, ast.ClassDef))
             and (node.name in NAMES or node.name.startswith("_aoc")
                  or node.name == "open_aoc_devices"))
         or (isinstance(node, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id.startswith("_AOC_")
                     for t in node.targets))]
DEFINITIONS = compile(ast.Module(body=NODES, type_ignores=[]), "glowback.py", "exec")


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.ns = {'ctypes': ctypes, 'wt': wt, 'byref': ctypes.byref,
                   'time': SimpleNamespace(sleep=Mock(), perf_counter=lambda: 0),
                   'NOT_AMBIENT_KINDS': {1, 2, 3}}
        exec(DEFINITIONS, self.ns)

    def test_setup_packet(self):
        setup = self.ns['_AocSetup'](0x40, 0x80, 0, 0xE9E0, 10)
        self.assertEqual(bytes(setup), bytes.fromhex('40800000e0e90a00'))

    def test_color_write_sequence(self):
        actual = []
        stamps = iter([0x8EFFFE, 0x8E0003])
        self.ns['_aoc_send'](lambda i, b: actual.append((i, b.hex())), (255, 0, 128), lambda: next(stamps))
        self.assertEqual(actual, [(0x0023,'00'), (0xE021,'10'), (0xE031,'10'),
                                  (0xE02F,'01'), (0xE03F,'01'),
                                  (0xE9E0,'00000301ff0080feff8e'), (0xE9E7,'0300')])

    def test_maximum_brightness_white(self):
        actual = []
        stamps = iter([0x8E4C58, 0x8E4CC6])
        self.ns['_aoc_send'](lambda i, b: actual.append((i, b)), (255,255,255), lambda: next(stamps))
        self.assertEqual(actual[-2], (0xE9E0, bytes.fromhex('00000301ffffff584c8e')))
        self.assertEqual(actual[-1], (0xE9E7, bytes.fromhex('c64c')))

    def test_timestamp_wrap(self):
        stamp = self.ns['_aoc_stamp']
        self.assertEqual(stamp(0), 0x8ED000)
        self.assertEqual(stamp(0x2FFF), 0x8EFFFF)
        self.assertEqual(stamp(0x3000), 0x8E0000)
        for elapsed in range(0, 3600000, 31):
            self.assertEqual(stamp(elapsed) >> 16, 0x8E)

    def test_device_path(self):
        match = self.ns['_aoc_path_matches']
        self.assertTrue(match(r'\\?\USB#VID_05F6&PID_AC37&MI_00#8&test#{guid}'))
        self.assertFalse(match(r'\\?\USB#VID_05F6&PID_AC37&MI_02#8&test#{guid}'))
        self.assertFalse(match(r'\\?\USB#VID_05F6&PID_AC38&MI_00#8&test#{guid}'))

    def test_filter(self):
        self.ns['_norm'] = lambda s: ''.join(c for c in s.upper() if c.isalnum())
        self.assertEqual(self.ns['open_aoc_devices']('unrelated'), ([], []))

    def test_release_only_after_use(self):
        dev = self.ns['AocWinUSBDevice'].__new__(self.ns['AocWinUSBDevice'])
        writes = []
        dev.active = False
        dev._write = lambda index, data: writes.append((index, data))
        dev._stamp = lambda: 0x8ED123
        self.ns['time'] = type('MockTime', (), {'sleep': staticmethod(lambda _: None)})
        dev.set_autonomous(True)
        self.assertFalse(writes)
        dev.send_all((1,2,3))
        self.assertTrue(dev.active)
        self.assertEqual(len(writes), 7)
        dev.set_autonomous(True)
        self.assertEqual(writes[7:], list(self.ns['_AOC_RELEASE']))
        self.assertFalse(dev.active)
        dev.set_autonomous(True)
        self.assertEqual(len(writes), 12)


    def device(self):
        dev = self.ns['AocWinUSBDevice'].__new__(self.ns['AocWinUSBDevice'])
        dev.active = False
        dev._write = Mock()
        dev._stamp = lambda: 0x8ED123
        return dev

    def test_resume_resends_complete_takeover(self):
        dev = self.device()
        dev.send_all((1, 2, 3))
        dev.set_autonomous(True)
        dev._write.reset_mock()
        dev.set_autonomous(False)
        self.assertFalse(dev._write.called)
        dev.send_all((4, 5, 6))
        self.assertEqual(dev._write.call_count, 7)
        self.assertEqual(dev._write.call_args_list[0].args, (0x0023, b'\x00'))
        self.assertTrue(dev.active)

    def test_failed_release_remains_retryable(self):
        dev = self.device()
        dev.active = True
        dev._write.side_effect = OSError('disconnected')
        with self.assertRaises(OSError):
            dev.set_autonomous(True)
        self.assertTrue(dev.active)
        dev._write.side_effect = None
        dev.set_autonomous(True)
        self.assertFalse(dev.active)

    def test_send_averages_colors(self):
        dev = self.device()
        dev.send_all = Mock()
        dev.send([(0, 20, 40), (100, 60, 80)])
        dev.send_all.assert_called_once_with((50, 40, 60))
        dev.send_all.reset_mock()
        dev.send([])
        dev.send_all.assert_not_called()

    def test_single_lamp_uses_whole_screen(self):
        lamp = self.ns['Lamp'](0, 0, 0, 0)
        uv = self.ns['lamp_uv']([lamp])
        self.assertEqual(uv, [(0.5, 0.5)])
        self.assertIsNone(self.ns['edge_point'](*uv[0]))

    def test_close_frees_handles_once_without_writes(self):
        dev = self.device()
        dev.handle, dev.h = 11, 22
        dev.usb = SimpleNamespace(WinUsb_Free=Mock())
        self.ns['k32'] = SimpleNamespace(CloseHandle=Mock())
        dev.close()
        dev.close()
        dev.usb.WinUsb_Free.assert_called_once_with(11)
        self.ns['k32'].CloseHandle.assert_called_once_with(22)
        dev._write.assert_not_called()
        self.assertIsNone(dev.handle)
        self.assertIsNone(dev.h)

    def test_closed_handle_rejects_write(self):
        dev = self.device()
        dev.handle = None
        with self.assertRaisesRegex(OSError, 'handle closed'):
            self.ns['AocWinUSBDevice']._write(dev, 0x0023, b'\x00')

    def test_short_transfer_is_an_error(self):
        dev = self.device()
        dev.handle = 11
        dev.usb = SimpleNamespace(WinUsb_ControlTransfer=Mock(return_value=True))
        with self.assertRaisesRegex(OSError, 'short write'):
            self.ns['AocWinUSBDevice']._write(dev, 0x0023, b'\x00')

    def test_discovery_skips_known_paths_case_insensitively(self):
        self.ns['_aoc_paths'] = lambda: iter(['KNOWN', 'new'])
        factory = self.ns['AocWinUSBDevice'] = Mock(return_value='opened')
        self.assertEqual(self.ns['open_aoc_devices']('', ['known']), (['opened'], []))
        factory.assert_called_once_with('new')

    def test_discovery_recovers_after_open_failure(self):
        self.ns['_aoc_paths'] = lambda: iter(['device'])
        factory = self.ns['AocWinUSBDevice'] = Mock()
        factory.side_effect = [OSError('unplugged'), 'reconnected']
        devs, skipped = self.ns['open_aoc_devices']('')
        self.assertEqual(devs, [])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(self.ns['open_aoc_devices'](''), (['reconnected'], []))

    def test_discovery_failure_is_reported(self):
        self.ns['_aoc_paths'] = Mock(side_effect=OSError('discovery failed'))
        devs, skipped = self.ns['open_aoc_devices']('')
        self.assertEqual(devs, [])
        self.assertIn('AOC WinUSB discovery:', skipped[0])

    def test_existing_backends_are_preserved(self):
        aoc, hid, orgb = self.device(), self.device(), self.device()
        self.ns['open_aoc_devices'] = Mock(return_value=([aoc], ['aoc note']))
        self.ns['enumerate_lamparrays'] = lambda: [('hid', 'HID', 1, 2)]
        self.ns['LampArray'] = Mock(return_value=hid)
        self.ns['open_openrgb_devices'] = Mock(return_value=([orgb], ['orgb note']))
        self.ns['wanted'] = lambda dev, filt: True
        args = SimpleNamespace()
        devs, skipped = self.ns['open_devices']('', ('known',), args)
        self.assertEqual(devs, [aoc, hid, orgb])
        self.assertEqual(skipped, ['aoc note', 'orgb note'])
        self.ns['open_aoc_devices'].assert_called_once_with('', ('known',))
        self.ns['open_openrgb_devices'].assert_called_once_with(args, ('known',))


if __name__ == '__main__':
    unittest.main(verbosity=2)
