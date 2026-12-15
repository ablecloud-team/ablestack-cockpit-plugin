"""Verify GFS2 volume and grow commands without touching LVM."""
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python/common'))
import gfs_devices


class GfsDeviceTests(unittest.TestCase):
    def test_grow_uses_aligned_extents_for_existing_volumes_without_a_capacity_ceiling(self):
        extent = 10**12
        for width, total in ((1, '85'), (2, '84')):
            with self.subTest(width=width), \
                 patch.object(gfs_devices, 'volume_geometry', return_value=(60 * extent, 25, extent, width)), \
                 patch.object(gfs_devices.os.path, 'samefile', return_value=True), \
                 patch.object(gfs_devices, 'output', return_value='/dev/vg/lv gfs2') as command:
                gfs_devices.extend_filesystem('vg/lv', '/mnt/gfs')
            self.assertEqual(command.call_args_list[1].args, ('lvextend', '--extents', total, '--', 'vg/lv'))
            self.assertEqual(command.call_args_list[2].args, ('gfs2_grow', '/mnt/gfs'))

    def test_wrong_mount_has_no_storage_side_effect(self):
        with patch.object(gfs_devices.os.path, 'samefile', return_value=False), \
             patch.object(gfs_devices, 'output', return_value='/dev/other/lv gfs2') as command:
            with self.assertRaisesRegex(ValueError, '마운트 경로가 일치하지 않습니다'):
                gfs_devices.extend_filesystem('vg/lv', '/mnt/gfs')
        self.assertEqual([entry.args[0] for entry in command.call_args_list], ['findmnt'])

    def test_distinct_block_devices_are_required(self):
        block = SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=1)
        second = SimpleNamespace(st_mode=stat.S_IFBLK, st_rdev=2)
        with patch.object(gfs_devices.os, 'stat', side_effect=[block, second]):
            gfs_devices.validate_block_devices(['/dev/lun1', '/dev/lun2'])
        with patch.object(gfs_devices.os, 'stat', return_value=block):
            with self.assertRaisesRegex(ValueError, '서로 다른 블록 장치'):
                gfs_devices.validate_block_devices(['/dev/lun1', '/dev/alias-of-lun1'])


if __name__ == '__main__':
    unittest.main()
