"""Exercise Standalone disk provisioning and installation stages with fake Linux devices."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python/common'), str(ROOT / 'python/react_bridge')]
import bridge
import local_storage
import operations
import workflows


class LocalStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='standalone-local-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.mountpoint = str(self.root / 'glue')
        self.fstab = self.root / 'fstab'
        self.original_fstab = 'UUID=system / xfs defaults 0 0\n'
        self.fstab.write_text(self.original_fstab)
        self.fstab.chmod(0o640)
        self.disk_parts = {'/dev/sdb': '/dev/sdb1', '/dev/nvme0n1': '/dev/nvme0n1p1'}
        self.aliases = {'/dev/disk/by-id/test-disk': '/dev/sdb'}
        self.partitioned = set()
        self.pvs = {}
        self.vg = False
        self.lv = False
        self.fstype = ''
        self.mounted = ''
        self.hide_mount = False
        self.commands = []
        self.fail_command = ''
        self.used = set()
        self.flags = {}

        self.enter(patch.object(local_storage, 'FSTAB', self.fstab))
        self.enter(patch.object(local_storage, 'MOUNT', self.mountpoint))
        self.enter(patch.object(subprocess, 'run', side_effect=self.run_command))
        realpath = os.path.realpath
        self.enter(patch.object(os.path, 'realpath', side_effect=lambda path, **kwargs:
                                self.aliases.get(path) or realpath(path, **kwargs)))

        package = ModuleType('ablestack')
        package.pluginpath = str(self.root)
        package.createReturn = lambda **fields: json.dumps(fields)
        remote = ModuleType('remote_session')
        remote.RemoteHost = Mock()
        sh = ModuleType('sh')
        sh.python3 = Mock()
        with patch.dict(sys.modules, {'ablestack': package, 'remote_session': remote, 'sh': sh}):
            self.local = self.load('python/local/local_manage.py')
            self.ccvm = self.load('python/vm/local_ccvm_manage.py')

    def enter(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def load(self, filename):
        spec = importlib.util.spec_from_file_location(Path(filename).stem + '_fixture', ROOT / filename)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def run_command(self, argv, **kwargs):
        def response(stdout='', stderr='', code=0):
            return subprocess.CompletedProcess(argv, code, stdout, stderr)

        self.commands.append(argv)
        command, *args = argv
        if command == self.fail_command:
            return response(stderr='simulated I/O failure', code=1)
        if command == 'lsblk':
            path = args[-1]
            if path not in self.disk_parts:
                return response(stderr='device missing', code=1)
            row = {'path': path, 'type': 'disk', 'ro': False, 'mountpoints': []}
            if path in self.partitioned or path in self.used:
                row['children'] = [{'path': self.disk_parts[path], 'type': 'part', 'ro': False,
                                    'mountpoints': ['/'] if path in self.used else [None]}]
            return response(json.dumps({'blockdevices': [row]}))
        if command == 'findmnt':
            return response(self.mounted) if self.mounted else response(code=1)
        if command == 'vgs':
            return response('  vg_glue\n' if self.vg else '')
        if command == 'pvs':
            return response(json.dumps({'report': [{'pv': [
                {'pv_name': p, 'vg_name': vg} for p, vg in self.pvs.items()
            ]}]}))
        if command == 'parted':
            self.partitioned.add(args[1])
        elif command == 'pvcreate':
            assert args[-1] in {self.disk_parts[path] for path in self.partitioned}
            self.pvs[args[-1]] = ''
        elif command == 'vgcreate':
            for partition in args[1:]:
                assert self.pvs[partition] == ''
                self.pvs[partition] = 'vg_glue'
            self.vg = True
        elif command == 'lvs':
            assert self.vg
            return response('  lv_glue\n' if self.lv else '')
        elif command == 'lvcreate':
            self.lv = True
        elif command == 'blkid':
            assert self.lv
            return response(self.fstype + '\n') if self.fstype else response(code=2)
        elif command == 'mkfs.xfs':
            assert self.lv and not self.fstype
            self.fstype = 'xfs'
        elif command == 'mount':
            assert self.fstype == 'xfs'
            assert args == ['-t', 'xfs', '/dev/vg_glue/lv_glue', self.mountpoint]
            assert f' {self.mountpoint} xfs ' not in self.fstab.read_text()
            if not self.hide_mount:
                self.mounted = '/dev/mapper/vg_glue-lv_glue xfs'
        elif command not in ('partprobe', 'udevadm', 'systemctl', 'lvchange'):
            raise AssertionError(f'Unexpected command {argv!r}')
        return response()

    def make(self, *paths):
        result = io.StringIO()
        with redirect_stdout(result), redirect_stderr(io.StringIO()):
            self.local.create_local_disk(list(paths))
        return json.loads(result.getvalue())

    def adapter(self):
        def tool(name, args, **kwargs):
            if name == 'local/local_manage.py':
                assert args[:2] == ['--create-local-disk', '--disks']
                return self.make(*args[2].split(','))
            assert name == 'ablestack_json/ablestackJson.py'
            assert self.mounted
            assert f' {self.mountpoint} xfs ' in self.fstab.read_text()
            self.flags[args[4]] = args[6]
            return {'code': 200}
        return Mock(tool=Mock(side_effect=tool), success=Mock(side_effect=bridge.success))

    def test_create_uses_discovered_partitions_and_one_persistent_xfs_volume(self):
        result = self.make('/dev/disk/by-id/test-disk', '/dev/nvme0n1')
        self.assertEqual(result['code'], 200, result)
        self.assertIn(['pvcreate', '--yes', '/dev/sdb1'], self.commands)
        self.assertIn(['pvcreate', '--yes', '/dev/nvme0n1p1'], self.commands)
        self.assertIn(['vgcreate', 'vg_glue', '/dev/sdb1', '/dev/nvme0n1p1'], self.commands)
        self.assertEqual(self.fstab.read_text(), self.original_fstab +
                         f'/dev/vg_glue/lv_glue {self.mountpoint} xfs defaults 0 0\n')
        self.assertEqual(self.fstab.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sum(args[0] == 'mkfs.xfs' for args in self.commands), 1)
        self.assertIn(['systemctl', 'daemon-reload'], self.commands)

    def test_all_disk_paths_are_validated_before_any_partition_is_changed(self):
        self.used.add('/dev/nvme0n1')
        for paths in [('/dev/sdb', '/dev/nvme0n1'), ('/dev/sdb', '/dev/disk/by-id/test-disk')]:
            with self.subTest(paths=paths):
                result = self.make(*paths)
                self.assertEqual(result['code'], 500, result)
        self.assertNotIn('parted', [argv[0] for argv in self.commands])

    def test_failure_reaches_cockpit_without_setting_the_completion_flag(self):
        self.fail_command = 'mkfs.xfs'
        adapter = self.adapter()
        request = {'method': 'POST', 'path': '/api/v1/cube/local/manage',
                   'body': {'action': 'create-local-disk', 'disks': ['/dev/sdb']}}
        with self.assertRaisesRegex(RuntimeError, 'XFS.*simulated I/O failure'):
            operations.dispatch(adapter, request)
        self.assertEqual(self.flags, {})
        self.assertEqual(self.fstab.read_text(), self.original_fstab)
        self.assertNotIn('mount', [argv[0] for argv in self.commands])

    def test_successful_mount_command_without_an_xfs_mount_is_a_failure(self):
        self.hide_mount = True
        result = self.make('/dev/sdb')
        self.assertEqual(result['code'], 500, result)
        self.assertIn('마운트되지 않았습니다', result['val'])
        self.assertEqual(self.fstab.read_text(), self.original_fstab)

    def test_mount_failure_can_retry_without_repartitioning_or_formatting(self):
        self.fail_command = 'mount'
        result = self.make('/dev/sdb')
        self.assertEqual(result['code'], 500, result)
        self.assertEqual(self.fstab.read_text(), self.original_fstab)
        self.fail_command = ''
        self.commands.clear()
        result = self.make('/dev/disk/by-id/test-disk')
        self.assertEqual(result['code'], 200, result)
        self.assertNotIn('parted', [argv[0] for argv in self.commands])
        self.assertNotIn('mkfs.xfs', [argv[0] for argv in self.commands])
        self.assertEqual(self.make('/dev/sdb')['code'], 200)
        self.assertEqual(self.fstab.read_text().count(self.mountpoint), 1)

    def test_conflicting_fstab_entry_is_preserved_and_blocks_creation(self):
        original = self.original_fstab + f'UUID=other {self.mountpoint} xfs defaults 0 0\n'
        self.fstab.write_text(original)
        result = self.make('/dev/sdb')
        self.assertEqual(result['code'], 500, result)
        self.assertNotIn('parted', [argv[0] for argv in self.commands])
        self.assertEqual(self.fstab.read_text(), original)

    def test_manual_and_deploy_job_routes_record_completion_after_storage_succeeds(self):
        adapter = self.adapter()
        body = {'action': 'create-local-disk', 'disks': ['/dev/sdb']}
        operations.dispatch(adapter, {'method': 'POST', 'path': '/api/v1/cube/local/manage', 'body': body})
        self.assertEqual(self.flags, {'local_configure': 'true'})
        profile = {'type': 'ablestack-standalone', 'hosts': [{'hostname': 'cube1'}]}
        with patch.multiple(bridge, props=lambda: {'bootstrap': self.flags}, cluster=lambda: profile,
                            configuration_prepared=lambda config: True, vm_state=lambda name: 'not deployed',
                            license_status=lambda: {'code': 200, 'val': {'status': 'active'}}):
            state = bridge.deployment_status()['data']
        self.assertEqual(state['stage'], 'cloud_vm_deploy')
        self.assertIn('deploy_cloud_vm', state['available_actions'])
        self.flags.clear()
        reporter = SimpleNamespace(step=lambda name, label, execute: execute())
        workflows.deploy(adapter, {'only': ['local_prepare'], 'local': body}, reporter)
        self.assertEqual(self.flags, {'local_configure': 'true'})
        self.assertEqual(sum(argv[0] == 'parted' for argv in self.commands), 1)

    def test_ccvm_image_is_not_copied_without_the_verified_local_mount(self):
        with patch.object(self.ccvm, 'copy_image') as copy:
            result = json.loads(self.ccvm.define_and_start_ccvm())
        self.assertEqual(result['code'], 500, result)
        self.assertIn('마운트되지 않았습니다', result['val'])
        copy.assert_not_called()


if __name__ == '__main__':
    unittest.main()
