"""Verify GFS2 volume and grow commands without touching LVM."""
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python/common'))
import gfs_devices


class GfsDeviceTests(unittest.TestCase):
    def test_mounted_capacity_returns_usage_for_the_selected_gfs2_mount(self):
        available = round(83.75 * 1024**4)
        used = round(88.14 * 1024**3)
        stdout = f'1B-blocks Used Avail Mounted on\n{available + used} {used} {available} /mnt/glue-gfs-1\n'
        stdout += '1024 512 512 /\n'
        with patch.object(gfs_devices.subprocess, 'run', return_value=SimpleNamespace(stdout=stdout)) as command:
            self.assertEqual(gfs_devices.gfs_mount_capacities(['/mnt/glue-gfs-1']), {
                '/mnt/glue-gfs-1': {'total_capacity': '83.84 TiB', 'used_capacity': '88.14 GiB',
                                    'available_capacity': '83.75 TiB', 'usage_percentage': '0.10 %'},
            })
        self.assertEqual(command.call_args.args[0][-4:], ['--type=gfs2', '--output=size,used,avail,target', '--', '/mnt/glue-gfs-1'])

    def test_mount_usage_timeout_keeps_the_rest_of_the_disk_inventory_available(self):
        with patch.object(gfs_devices.subprocess, 'run', side_effect=subprocess.TimeoutExpired('df', 8)):
            self.assertEqual(gfs_devices.gfs_mount_capacities(['/mnt/glue-gfs-1']), {})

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
