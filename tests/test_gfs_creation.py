"""Exercise first-time GFS2 creation without accessing real disks."""
import importlib.util
import io
import json
from pathlib import Path
import shlex
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class GfsCreationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='gfs create ')
        self.root = Path(self.temporary.name)
        properties = self.root / 'tools/properties'
        properties.mkdir(parents=True)
        (properties / 'cluster.json').write_text(json.dumps({'clusterConfig': {'type': 'ablestack-hci-filesystem'}}))
        self.config = properties / 'ablestack.json'
        self.original = {'bootstrap': {'ccvm': 'true'}, 'gfs': {'journal_size_mb': 512, 'resource_group_size_mb': 1024}}
        self.config.write_text(json.dumps(self.original))
        self.config.chmod(0o640)
        package = types.ModuleType('ablestack')
        package.pluginpath = str(self.root)
        package.createReturn = lambda **values: json.dumps(values)
        remote = types.ModuleType('remote_session')
        remote.RemoteHost = Mock()
        with patch.dict(sys.modules, {'ablestack': package, 'remote_session': remote, 'paramiko': types.ModuleType('paramiko')}):
            spec = importlib.util.spec_from_file_location('gfs_test_module', ROOT / 'python/gfs/gfs_manage.py')
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)
        self.commands = []
        self.module.run_command = Mock(side_effect=self.command)
        self.module.connect_to_host = Mock(return_value=Mock())
        self.module.get_lv_path = Mock(return_value='/dev/vg_test/lv_test')
        identify = patch.object(self.module.writesame, 'identify', return_value=(None, ''))
        self.identify = identify.start()
        self.addCleanup(identify.stop)

    def tearDown(self):
        self.temporary.cleanup()

    def command(self, command, *args, **kwargs):
        self.commands.append((command, kwargs))
        return 'sdb sdc' if command.startswith('lsblk ') else ''

    def create(self, disks):
        output = io.StringIO()
        with patch.object(self.module.time, 'sleep'), patch.object(self.module.subprocess, 'call', return_value=0), redirect_stdout(output):
            self.module.create_gfs(disks, 'vg_test', 'lv_test', 'data-gfs', '/mnt/data', 'test-cluster', 2,
                                   ['node-1'])
        return json.loads(output.getvalue())

    def test_first_install_with_one_or_more_luns_uses_linear_storage(self):
        self.original['gfs'].update(stripe_size_kib=999, max_filesystem_size_tb=1)
        self.config.write_text(json.dumps(self.original))
        for product in ('ablestack-vm', 'ablestack-hci-filesystem'):
            for disks in (['/dev/sdb'], ['/dev/sdb', '/dev/sdc']):
                with self.subTest(product=product, disks=disks), patch.object(self.module, 'validate_block_devices'):
                    self.module.os_type = product
                    self.commands.clear()
                    result = self.create(disks)
                    self.assertEqual(result['code'], 200, result)
                    vg = next(cmd for cmd, _ in self.commands if cmd.startswith('vgcreate '))
                    for disk in disks:
                        self.assertIn(disk, vg)
                    lv, options = next((cmd, opts) for cmd, opts in self.commands if cmd.startswith('lvcreate '))
                    args = shlex.split(lv)
                    self.assertEqual(args[args.index('--type') + 1], 'linear')
                    self.assertEqual(args[args.index('-l') + 1], '100%FREE')
                    self.assertNotIn('-i', args)
                    self.assertNotIn('-I', args)
                    self.assertFalse(options['suppress_errors'])
                    mkfs = next(cmd for cmd, _ in self.commands if cmd.startswith('mkfs.gfs2 '))
                    self.assertIn('-J 512 -r 1024', mkfs)
        self.assertEqual(json.loads(self.config.read_text()), self.original)

    def test_empty_or_duplicate_disks_fail_before_partitioning(self):
        for disks in ([], [''], ['/dev/sdb', '/dev/sdb']):
            with self.subTest(disks=disks):
                self.assertEqual(self.create(disks)['code'], 500)
                self.assertEqual(self.commands, [])

    def test_existing_vm_volume_group_is_preserved(self):
        self.module.os_type = 'ablestack-vm'
        self.module.run_command.side_effect = None
        self.module.run_command.return_value = 'vg_test\n'
        with patch.object(self.module, 'validate_block_devices'):
            result = self.create(['/dev/sdb', '/dev/sdc'])
        self.assertIn('볼륨 그룹이 이미 존재합니다', result['val'])
        self.module.run_command.assert_called_once_with('vgs --noheadings -o vg_name', suppress_errors=False)

    def test_failed_lvcreate_stops_before_mkfs(self):
        def command(value, *args, **kwargs):
            if value.startswith('lvcreate '):
                raise RuntimeError('simulated LVM failure')
            return self.command(value, *args, **kwargs)

        self.module.run_command.side_effect = command
        self.assertIn('simulated LVM failure', self.create(['/dev/sdb', '/dev/sdc'])['val'])
        self.assertFalse(any(cmd.startswith('mkfs.gfs2 ') for cmd, _ in self.commands))

    def test_writesame_path_failure_stops_before_partitioning(self):
        self.identify.return_value = ('naa.test', 'mpath-test')
        with patch.object(self.module.writesame, 'protect_luns', side_effect=ValueError('node-1 · naa.test · missing path')):
            self.assertIn('node-1 · naa.test · missing path', self.create(['/dev/disk/by-id/dm-uuid-mpath-test'])['val'])
        self.assertEqual(self.commands, [])


if __name__ == '__main__':
    unittest.main()
