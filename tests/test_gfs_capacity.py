"""Verify GFS2 limits with fixture device sizes and LVM reports."""
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python/common'))
import gfs_capacity as capacity


TB = capacity.BYTES_PER_TB


class GfsCapacityTests(unittest.TestCase):
    def test_default_override_and_invalid_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'ablestack.json'
            self.assertEqual(capacity.max_filesystem_size_tb(config), 64)
            config.write_text('{"gfs":{"max_filesystem_size_tb":80}}')
            self.assertEqual(capacity.max_filesystem_size_tb(config), 80)
            config.write_text('{"gfs":{"max_filesystem_size_tb":true}}')
            with self.assertRaisesRegex(ValueError, 'max_filesystem_size_tb'):
                capacity.max_filesystem_size_tb(config)

    def test_both_expansion_methods_include_current_lv_and_free_extents(self):
        with patch.object(capacity, 'volume_geometry', return_value=(60 * TB, 2, TB, 1)), \
             patch.object(capacity, 'disk_bytes', return_value=2 * TB), \
             patch.object(capacity, 'resize_devices', return_value=[('/dev/dm-1', '/dev/dm-2', 1, 62 * TB)]), \
             patch.object(capacity, 'block_size', return_value=64 * TB):
            add_lun = capacity.capacity_estimate(64, ['/dev/sda'], 'vg/lv')
            resize = capacity.capacity_estimate(64, volume='vg/lv', resize=True)
            self.assertEqual(add_lun, resize)
            self.assertTrue(resize['allowed'])
            self.assertEqual(resize['estimated_size_bytes'], 64 * TB)
            self.assertFalse(capacity.capacity_estimate(63, volume='vg/lv', resize=True)['allowed'])

    def test_multiple_luns_are_summed_for_one_filesystem(self):
        devices = {path: SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=index)
                   for index, path in enumerate(('/dev/lun1', '/dev/lun2', '/dev/lun3'), 1)}
        sizes = {'/dev/lun1': 32 * TB, '/dev/lun2': 32 * TB, '/dev/lun3': 33 * TB}
        with patch.object(capacity.os, 'stat', side_effect=devices.__getitem__), \
             patch.object(capacity, 'block_size', side_effect=sizes.__getitem__):
            self.assertTrue(capacity.capacity_estimate(64, ['/dev/lun3'])['allowed'])
            self.assertTrue(capacity.capacity_estimate(64, ['/dev/lun1', '/dev/lun2'])['allowed'])
            over = capacity.capacity_estimate(64, ['/dev/lun1', '/dev/lun3'])
            self.assertEqual(over['estimated_size_bytes'], 65 * TB)
            self.assertFalse(over['allowed'])
            with self.assertRaisesRegex(ValueError, '64 TB'):
                capacity.require_capacity(64, over['estimated_size_bytes'])

    def test_final_check_blocks_lvm_and_grow_if_metadata_is_over_limit(self):
        with patch.object(capacity, 'volume_geometry', return_value=(60 * TB, 5, TB, 1)), \
             patch.object(capacity, 'max_filesystem_size_tb', return_value=64), \
             patch.object(capacity.os.path, 'samefile', return_value=True), \
             patch.object(capacity, 'output', return_value='/dev/vg/lv gfs2') as command:
            with self.assertRaisesRegex(ValueError, '64 TB'):
                capacity.extend_filesystem('vg/lv', '/mnt/gfs', 'fixture.json')
        self.assertEqual([call.args[0] for call in command.call_args_list], ['findmnt'])

    def test_aligned_extent_target_is_absolute_and_grow_checks_actual_lv_size(self):
        with patch.object(capacity, 'volume_geometry', return_value=(58 * TB, 5, TB, 2)), \
             patch.object(capacity, 'max_filesystem_size_tb', return_value=64), \
             patch.object(capacity.os.path, 'samefile', return_value=True), \
             patch.object(capacity, 'output', return_value='/dev/vg/lv gfs2') as command, \
             patch.object(capacity, 'block_size', return_value=62 * TB):
            capacity.extend_filesystem('vg/lv', '/mnt/gfs', 'fixture.json')
        self.assertEqual(command.call_args_list[1].args, ('lvextend', '--extents', '62', '--', 'vg/lv'))
        self.assertEqual(command.call_args_list[2].args, ('gfs2_grow', '/mnt/gfs'))
