"""No game files, hardware or system queries. Synthetic EVO configuration bytes only."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'client'))
import fresh_profile as fp
import profile_check as pc


DEVICE = ('vJoy Device', '{11111111-1111-1111-1111-111111111111}',
          '{22222222-2222-2222-2222-222222222222}')
VIRTUAL = fp._virtual_device(DEVICE)
PHYSICAL = fp._block(1, fp._block(1, fp._block(1, b'Physical Pad') + fp._block(2, b'0')))


def preset(devices):
    body = fp._block(1, devices) + fp._block(2, b'kb') + fp._block(50, b'cfg')
    return fp._block(2, fp._block(1, b'type.googleapis.com/InputConfiguration') + fp._block(2, body))


def change(mapping, fn):
    record = next(fp._fields(mapping, {1: 2}))[1]
    parts = list(fp._fields(record, {1: 2, 2: 2, 3: 2, 4: 2}, (2, 3, 4)))
    return fp._block(1, b''.join(fn([raw for _, _, raw in parts])))


class ProfileCheck(unittest.TestCase):
    def setUp(self):
        self.active = PHYSICAL + VIRTUAL
        self.template = preset(self.active)
        self.enterContext(patch.object(fp, '_attached', side_effect=AssertionError('no device query')))
        self.enterContext(patch.object(fp, '_kernel', side_effect=AssertionError('no Win32 calls')))

    def status(self, expected):
        def read(path):
            if path == Path('fake/Input') / fp.NAME:
                blob = self.template
            elif path == Path('fake') / pc._ACTIVE:
                blob = self.active
            else:
                raise AssertionError('unexpected file access')
            if blob is None:
                raise FileNotFoundError
            return blob
        with patch.object(pc, '_read', side_effect=read):
            result = pc.check('fake')
        self.assertEqual(result.code, expected)
        self.assertEqual(result.matched, expected == 'matched')
        for identifier in DEVICE[1:]:
            self.assertNotIn(identifier.strip('{}'), repr(result))
        return result

    def test_valid_even_when_records_reordered_or_controller_changed(self):
        self.status('matched')
        self.active = change(VIRTUAL, lambda fields: fields[::-1]) + PHYSICAL
        self.status('matched')
        self.active = VIRTUAL
        self.status('matched')

    def test_saved_preset_is_not_live_configuration(self):
        self.active = PHYSICAL
        self.status('not_applied')
        self.template = None
        self.status('missing_preset')

    def test_missing_shift_and_axis(self):
        self.active = change(VIRTUAL, lambda fields: fields[:1] + fields[2:-1])
        result = self.status('missing_bindings')
        self.assertIn('升挡', result.message)
        self.assertIn('离合', result.message)

    def test_corrupt_preset_cannot_match_itself(self):
        self.active = change(VIRTUAL, lambda fields: fields[:-1])
        self.template = preset(self.active)
        self.status('missing_bindings')
        self.template = preset(PHYSICAL)
        self.status('missing_bindings')

    def test_wrong_instance_or_changed_axis_settings(self):
        self.active = fp._virtual_device((DEVICE[0], DEVICE[1].replace('1', 'a'), DEVICE[2]))
        self.status('mismatch')
        self.active = VIRTUAL.replace(bytes((40, 1, 48, 1)), bytes((40, 0, 48, 1)), 1)
        self.status('mismatch')

    def test_missing_unreadable_ambiguous_or_truncated(self):
        for data in (None, VIRTUAL[:-1], VIRTUAL + VIRTUAL, b'\xff'):
            self.active = data
            self.status('unknown')
        self.template = b'\x12\x7f'
        self.status('unknown')
        with patch.object(pc, '_read', side_effect=PermissionError):
            self.assertEqual(pc.check('fake').code, 'unknown')

    def test_reads_only_binary_bounded_streams_and_rejects_links(self):
        with (patch.object(Path, 'is_symlink', return_value=True),
              patch.object(Path, 'open', side_effect=AssertionError('no reads through links'))):
            self.assertEqual(pc.check('fake').code, 'unknown')
        with (patch.object(Path, 'is_symlink', return_value=False),
              patch.object(Path, 'is_junction', create=True, return_value=False),
              patch.object(Path, 'is_file', return_value=True),
              patch.object(Path, 'open', return_value=io.BytesIO(b'0' * (pc._LIMIT + 1))) as stream):
            self.assertEqual(pc.check('fake').code, 'unknown')
            stream.assert_called_once_with('rb')


if __name__ == '__main__':
    unittest.main()
