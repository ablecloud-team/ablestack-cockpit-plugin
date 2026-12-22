"""Exercise HCI add-on preflight, provisioning, and recovery with fixture LUNs."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python/react_bridge'), str(ROOT / 'python/gfs')]
import hci_gfs as hci
import hci_luns
import gfs_initialize
import lvm_initialize_policy
from disk_initialize import CONFIRMATION
from operations import dispatch


class HciGfsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        override = patch.object(hci, 'STATE', self.directory)
        override.start()
        self.addCleanup(override.stop)
        self.nodes = {f'cube{i}': f'192.0.2.{i}' for i in range(1, 4)}
        hostname = patch.object(hci.socket, 'gethostname', return_value='cube1')
        hostname.start()
        self.addCleanup(hostname.stop)
        self.disks = ['/dev/disk/by-id/dm-uuid-mpath-fixture', '/dev/disk/by-id/wwn-0x60012211']
        self.body = {'action': 'add-hci-gfs', 'disks': self.disks, 'stonith': []}
        self.profile = {'type': 'ablestack-hci',
                        'hosts': [{'hostname': name, 'ablecube': ip} for name, ip in self.nodes.items()],
                        'pcsCluster': {f'hostname{i}': ip for i, ip in enumerate(self.nodes.values(), 1)}}
        self.a = Mock(cluster=Mock(return_value=self.profile), props=Mock(return_value={}),
                      success=Mock(side_effect=lambda response: response), ROOT=ROOT)
        self.status = ET.fromstring('<crm_mon><resources><resource id="cloudcenter_res" role="Started">'
                                    '<node name="192.0.2.1"/></resource></resources></crm_mon>')
        self.cib = ET.fromstring('<configuration><resources><primitive id="cloudcenter_res"/></resources></configuration>')
        policy = patch.object(hci, 'protect_disks', return_value={})
        self.policy = policy.start()
        self.addCleanup(policy.stop)

    def test_hci_wizard_adds_mount_and_records_completion_without_rebuilding_pcs(self):
        a = self.a
        a.command.side_effect = lambda args, **kwargs: (
            'totem.cluster_name (str) = custom_hci' if args[0] == 'corosync-cmapctl' else '')
        with patch.object(hci.pcs, 'wait_for_cluster', return_value=(self.status, self.nodes)), \
             patch.object(hci.pcs, 'cib', return_value=self.cib), patch.object(hci.pcs, 'verify_fences', return_value={}), \
             patch.object(hci, 'volume_groups', return_value={'vg_glue_1'}), \
             patch.object(hci, 'validate_luns', return_value=dict.fromkeys(self.disks, 1000)) as validate, \
             patch.object(hci, 'checked') as helper, patch.object(hci.pcs, 'ensure_locking') as locking, \
             patch.object(hci.pcs, 'wait_for_storage') as storage, patch.object(hci, 'provision') as provision, \
             patch.object(hci, 'verify_mounts') as mounted, patch.object(hci, 'flag') as flag:
            result = dispatch(a, {'path': '/api/v1/cube/gfs/manage', 'method': 'POST', 'body': self.body})
        locking.assert_called_once_with(a, self.cib)
        storage.assert_called_once_with(a, self.nodes, self.cib, check_locking=True)
        self.assertEqual(validate.call_count, 3)
        plan = provision.call_args.args[1]
        self.assertEqual(plan['vg'], 'vg_glue_2')
        provision.assert_called_once_with(a, plan, 'custom_hci', 3, False)
        self.policy.assert_called_once_with(self.disks, self.nodes)
        mounted.assert_called_once_with(a, self.nodes, plan)
        flag.assert_called_once_with(a, 'bootstrap', 'gfs_configure', all_hosts=True)
        self.assertEqual(result['val']['mount_point'], '/mnt/glue-gfs-2')
        self.assertEqual(helper.call_count, 6)
        updates = [call for call in a.command.call_args_list if call.args[0][0] == 'cibadmin']
        additions = ET.fromstring(updates[0].kwargs['stdin'])
        self.assertIsNone(additions.find(".//*[@id='cloudcenter_res']"))
        self.assertEqual(additions.find('.//rsc_order').get('first'), 'glue-locking-clone')
        self.assertFalse(any(item in call.args[0] for item in ('setup', 'destroy', 'cleanup', 'stop')
                             for call in a.command.call_args_list))

    def test_missing_or_different_lun_on_any_member_blocks_storage_changes(self):
        row = {'size_bytes': 1000, 'blocked': False, 'in_use': False}
        for invalid in ({}, {self.disks[0]: dict(row, size_bytes=999)}, {self.disks[0]: dict(row, in_use=True)}):
            with self.subTest(invalid=invalid), patch.object(hci, 'inventory_on',
                    side_effect=[{self.disks[0]: row}, invalid]):
                with self.assertRaisesRegex(ValueError, 'cube2'):
                    hci.validate_luns(self.a, self.nodes, [self.disks[0]])

    def test_unreachable_ipmi_blocks_fencing_changes_on_running_hci(self):
        devices = [{'hostname': name, 'ipaddr': f'192.0.2.{i}', 'login': 'fixture', 'passwd': 'fixture'}
                   for i, name in enumerate(self.nodes, 11)]
        prepare = Mock()
        with patch.object(hci.pcs, 'wait_for_cluster', return_value=(self.status, self.nodes)), \
             patch.object(hci.pcs, 'cib', return_value=self.cib), \
             patch.object(hci.pcs, 'verify_ipmi', side_effect=[None, RuntimeError('cube3 IPMI response failed')]):
            with self.assertRaisesRegex(RuntimeError, 'cube3 IPMI response failed'):
                hci.pcs.configure_fencing(self.a, self.nodes, devices, prepare_lvm=prepare)
        self.a.command.assert_not_called()
        prepare.assert_not_called()

    def test_provision_uses_a_shared_vg_and_does_not_reformat_existing_gfs2(self):
        plan = {'vg': 'vg_glue_1', 'lv': 'lv_glue_1', 'name': 'glue-gfs-1', 'disks': self.disks}
        for retry in (False, True):
            with self.subTest(retry=retry):
                a = self.a
                a.command.reset_mock()
                a.command.side_effect = lambda args, **kwargs: json.dumps({'signatures':
                    [{'type': 'gfs2', 'label': 'custom_hci:glue-gfs-1'}] if retry else []}) if args[0] == 'wipefs' else ''
                rows = [{'lv_name': plan['lv']}] if retry else []
                with patch.object(hci, 'verify_pvs'), patch.object(hci, 'report_rows', return_value=rows):
                    hci.provision(a, plan, 'custom_hci', 3, retry)
                commands = [call.args[0] for call in a.command.call_args_list]
                if retry:
                    self.assertFalse(any(cmd[0] in ('vgcreate', 'lvcreate', 'mkfs.gfs2') for cmd in commands))
                else:
                    self.assertIn(['vgcreate', '--shared', plan['vg'], *self.disks], commands)
                    self.assertIn('custom_hci:glue-gfs-1', next(cmd for cmd in commands if cmd[0] == 'mkfs.gfs2'))

    def test_registered_gfs_retry_waits_for_mounts_before_marking_completion(self):
        plan = {'vg': 'vg_glue_1', 'lv': 'lv_glue_1', 'name': 'glue-gfs-1', 'mount': '/mnt/glue-gfs-1',
                'disks': self.disks, 'sizes': {}}
        primitive = ET.SubElement(self.cib.find('resources'), 'primitive', id=plan['name'])
        ET.SubElement(ET.SubElement(primitive, 'instance_attributes'), 'nvpair', name='device',
                      value='/dev/vg_glue_1/lv_glue_1')
        self.a.command.return_value = 'totem.cluster_name (str) = custom_hci'
        with patch.object(hci, 'hashlib') as hashlib, patch.object(hci.pcs, 'wait_for_cluster',
                return_value=(self.status, self.nodes)), patch.object(hci.pcs, 'cib', return_value=self.cib), \
             patch.object(hci, 'verify_pvs'), patch.object(hci, 'provision') as provision, \
             patch.object(hci, 'verify_mounts', side_effect=RuntimeError('mount failed')), patch.object(hci, 'flag') as flag:
            hashlib.sha256.return_value.hexdigest.return_value = 'fixture'
            (self.directory / 'fixture.json').write_text(json.dumps(plan))
            with self.assertRaisesRegex(RuntimeError, 'mount failed'):
                hci.apply(self.a, self.body)
        provision.assert_not_called()
        flag.assert_not_called()


class HciLunInventoryTests(unittest.TestCase):
    def test_ignores_internal_devices_and_selects_multipath_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / 'by-id'
            directory.mkdir()
            for alias, target in {'wwn-sata-root': '/dev/sda', 'dm-uuid-mpath-san': '/dev/dm-1',
                                  'wwn-fc-standalone': '/dev/sdd'}.items():
                (directory / alias).symlink_to(target)
            paths = [
                {'type': 'disk', 'tran': 'sata', 'path': '/dev/sda', 'size': 1000},
                *[{'type': 'disk', 'tran': 'fc', 'path': f'/dev/{dev}',
                   'children': [{'type': 'mpath', 'path': '/dev/dm-1', 'size': 2000}]} for dev in ('sdb', 'sdc')],
                {'type': 'disk', 'tran': 'iscsi', 'path': '/dev/sdd', 'size': 3000},
            ]
            with patch.object(hci_luns, 'BY_ID', directory), patch.object(hci_luns, 'vm_disks', return_value={'/dev/sdd'}), \
                 patch.object(hci_luns, 'LUN_ID', Mock(fullmatch=Mock(return_value=True))), \
                 patch.object(hci_luns, 'output', side_effect=lambda *args: json.dumps(
                     {'blockdevices': paths} if args[0] == 'lsblk' else {'signatures': []})):
                disks = hci_luns.inventory()['val']['blockdevices']
        self.assertEqual([disk['path'] for disk in disks], ['/dev/dm-1', '/dev/sdd'])
        self.assertEqual([disk['in_use'] for disk in disks], [False, True])

    def test_partition_initialization_removes_signatures_before_resetting_partition_table(self):
        path = '/dev/disk/by-id/dm-uuid-mpath-fixture'
        stamp = {'device': 1, 'inode': 1}
        row = {'id': path, 'path': path, 'device': '/dev/dm-1', 'identity': 'fixture', 'type': 'mpath',
               'size_bytes': 1000, 'device_key': hci_luns.fingerprint((path, '/dev/dm-1', 1000, stamp)),
               'can_initialize': True, 'partitions': ['/dev/dm-2'], 'partition_stamps': {'/dev/dm-2': stamp},
               'required_paths': [], 'lvm_groups': []}
        with patch.object(hci_luns, 'initialization_rows', return_value=[row]), \
             patch.object(hci_luns, 'real', return_value='/dev/dm-1'), patch.object(hci_luns, 'device_stamp', return_value=stamp), \
             patch.multiple(hci_luns, output=Mock(), reset_partition_table=Mock(), refresh_partitions=Mock()):
            calls = Mock()
            for name in ('output', 'reset_partition_table', 'refresh_partitions'):
                calls.attach_mock(getattr(hci_luns, name), name)
            hci_luns.erase_luns({'confirmation': CONFIRMATION, 'devices': [{'path': path, 'identity': 'fixture'}]})
            self.assertEqual(calls.mock_calls, [
                call.output('wipefs', '--all', '--lock=nonblock', '--', '/dev/dm-2'),
                call.output('kpartx', '-d', '-s', path),
                call.reset_partition_table(path),
                call.output('wipefs', '--all', '--lock=nonblock', '--', path),
            ])

    def test_verify_refreshes_multipath_and_single_path_without_erasing_either(self):
        for kind in ('mpath', 'disk'):
            with self.subTest(kind=kind):
                path = '/dev/disk/by-id/dm-uuid-mpath-fixture' if kind == 'mpath' else '/dev/disk/by-id/wwn-0x6001'
                device = '/dev/dm-1' if kind == 'mpath' else '/dev/sdc'
                row = {'path': path, 'device': device, 'device_key': 'fixed', 'type': kind, 'erase_reason': '', 'blocked': False,
                       'partitions': ['/dev/dm-2' if kind == 'mpath' else '/dev/sdc1'], 'in_use': True}
                with patch.object(hci_luns, 'initialization_rows', side_effect=[[row],
                        [dict(row, partitions=[], in_use=False)]]), patch.object(hci_luns, 'output') as output, \
                     patch.object(hci_luns, 'refresh_partitions') as refresh:
                    self.assertEqual(hci_luns.verify_erase({'path': path, 'device_key': 'fixed'}), {'code': 200})
                refresh.assert_called_once_with(device)
                self.assertEqual(output.call_args_list, [call('kpartx', '-d', '-s', path)] if kind == 'mpath' else [])

    def test_protected_partition_cannot_be_initialized(self):
        device = {'type': 'mpath', 'path': '/dev/dm-1', 'size': 1000,
                  'children': [{'type': 'part', 'path': '/dev/dm-2', 'fstype': 'crypto_LUKS'}]}
        candidate = hci_luns.erase_metadata(device, '/dev/disk/by-id/dm-uuid-mpath-fixture', device['path'], [], False)
        self.assertFalse(candidate['can_initialize'])
        self.assertIn('암호화', candidate['erase_reason'])


class LvmInitializationPolicyTests(unittest.TestCase):
    def setUp(self):
        group = {'vg_name': 'vg_glue', 'vg_uuid': 'vg-uuid', 'pv_count': '2', 'vg_missing_pv_count': '0', 'vg_seqno': '3'}
        self.group = [dict(group, pv_name=f'/dev/pv{i}', pv_uuid=f'pv-uuid-{i}') for i in range(2)]
        self.orphan = dict(group, pv_name='/dev/pv2', pv_uuid='pv-uuid-2', vg_name='', vg_uuid='', pv_count='0')

    def test_group_members_must_be_selected_together_and_orphan_is_independent(self):
        rows = self.classify([*self.group, self.orphan])
        self.assertEqual([row['required_paths'] for row in rows], [['lun0', 'lun1'], ['lun0', 'lun1'], ['lun2']])
        self.assertTrue(all(not row['erase_reason'] for row in rows))
        with self.assertRaisesRegex(ValueError, '모든 LUN'):
            hci_luns.validate_required_luns([dict(rows[0], path='lun0')])
        hci_luns.validate_required_luns([dict(rows[2], path='lun2')])

    def test_in_use_registered_and_incomplete_groups_are_rejected(self):
        for pvs, active, sources, registered, cause in (
            (self.group, 'LVM-vguuidlvuuid', set(), set(), '활성'),
            (self.group, '', {'/dev/mapper/vg_glue-lv_glue'}, set(), '등록'),
            (self.group, '', set(), {'vg_glue'}, '등록'),
            ([dict(self.group[0], vg_missing_pv_count='1')], '', set(), set(), '누락'),
        ):
            with self.subTest(cause=cause, pvs=pvs):
                rows = self.classify(pvs, active, sources, registered)
                self.assertIn(cause, rows[0]['erase_reason'])

    def classify(self, pvs, active='', sources=(), registered=()):
        rows = [{'id': f'lun{i}', 'lvm_devices': {f'/dev/pv{i}': f'pv-uuid-{i}'}, 'required_paths': [],
                 'erase_reason': '', 'lvm_groups': []} for i in range(3)]
        with patch.object(lvm_initialize_policy, 'configured_storage', return_value=(sources, registered)), \
             patch.object(lvm_initialize_policy, 'output', side_effect=[json.dumps({'report': [{'pv': pvs}]}), active]):
            lvm_initialize_policy.apply_lvm_policy(rows, set())
        return rows


class GfsInitializationTests(unittest.TestCase):
    def setUp(self):
        self.nodes = {'cube1': '192.0.2.1', 'cube2': '192.0.2.2'}
        self.path = '/dev/disk/by-id/wwn-0x6001'
        self.request = {'scope': 'gfs', 'confirmation': CONFIRMATION, 'devices': [{'path': self.path, 'identity': 'ui-id'}]}
        self.row = {'path': self.path, 'identity': 'ui-id', 'size_bytes': 1000, 'device_key': 'origin-key',
                    'can_initialize': True, 'reason': '', 'required_paths': [], 'lvm_groups': []}
        self.peer = dict(self.row, identity='peer-id', device_key='peer-key')
        self.a = Mock(success=Mock(side_effect=lambda reply: reply))
        for override in (patch.object(gfs_initialize, 'storage_nodes', return_value=self.nodes),
                         patch.object(gfs_initialize.socket, 'gethostname', return_value='cube1'),
                         patch.object(gfs_initialize, 'operation_lock')):
            override.start()
            self.addCleanup(override.stop)

    def test_initialize_once_then_verify_on_every_host(self):
        self.a.tool.side_effect = [{'code': 200, 'results': [{'path': self.path, 'status': 'completed', 'message': ''}]},
                                   {'code': 200}, {'code': 200}]
        with patch.object(gfs_initialize, 'host_inventory', side_effect=[[self.row], [self.peer]] * 2):
            result = dispatch(self.a, {'method': 'POST', 'path': '/api/v1/cube/disk/initialize', 'body': self.request})
        calls = self.a.tool.call_args_list
        self.assertEqual([(call.args[1][0], call.kwargs['target']) for call in calls],
                         [('initialize', 'cube1'), ('verify-erase', 'cube1'), ('verify-erase', 'cube2')])
        self.assertEqual(json.loads(calls[-1].kwargs['stdin'])['device_key'], 'peer-key')
        self.assertTrue(result['success'])

    def test_initialization_inventory_excludes_blank_luns(self):
        pending = dict(self.row, in_use=True, label='Used LUN', state='파티션 있음')
        blank = dict(pending, path='/dev/disk/by-id/wwn-0x6002', in_use=False, can_initialize=False)
        with patch.object(gfs_initialize, 'host_inventory', side_effect=[[pending, blank], [self.peer]]):
            result = dispatch(self.a, {'method': 'GET', 'path': '/api/v1/cube/disk/initialize?scope=gfs'})
        self.assertEqual([row['path'] for row in result['disks']], [self.path])

    def test_verification_attempts_other_hosts_even_if_the_first_refresh_fails(self):
        self.a.tool.side_effect = [RuntimeError('커널 장치 갱신 실패'), {'code': 200}, {'code': 200}]
        with self.assertRaisesRegex(RuntimeError, 'cube1 · 커널 장치 갱신 실패'):
            gfs_initialize.verify_on_hosts(self.a, self.path, {'cube1': self.row, 'cube2': self.peer, 'cube3': self.peer}, True)
        self.assertEqual([call.kwargs['target'] for call in self.a.tool.call_args_list], ['cube1', 'cube2', 'cube3'])

    def test_peer_in_use_or_changed_identity_blocks_the_write(self):
        for peer in ({**self.peer, 'can_initialize': False, 'reason': '마운트 중'},
                     {**self.peer, 'size_bytes': 900}):
            with self.subTest(peer=peer), patch.object(gfs_initialize, 'host_inventory', side_effect=[[self.row], [peer]]):
                with self.assertRaisesRegex(ValueError, 'cube2'):
                    gfs_initialize.apply(self.a, self.request, 'cube1')
        with patch.object(gfs_initialize, 'host_inventory', side_effect=[[self.row], [self.peer], [self.row],
                                                                         [dict(self.peer, identity='changed')]]):
            with self.assertRaisesRegex(ValueError, '변경되었습니다'):
                gfs_initialize.apply(self.a, self.request, 'cube1')
        self.a.tool.assert_not_called()

    def test_incomplete_group_selection_is_rejected_before_any_write(self):
        grouped = dict(self.row, required_paths=[self.path, '/dev/disk/by-id/wwn-0x6002'])
        with patch.object(gfs_initialize, 'host_inventory', return_value=[grouped]):
            with self.assertRaisesRegex(ValueError, '모든 LUN'):
                gfs_initialize.apply(self.a, self.request, 'cube1')
        self.a.tool.assert_not_called()

    def test_incorrect_confirmation_is_rejected_before_accessing_disks(self):
        with patch.object(gfs_initialize, 'host_inventory') as probe:
            with self.assertRaisesRegex(ValueError, CONFIRMATION):
                gfs_initialize.apply(self.a, dict(self.request, confirmation=CONFIRMATION + ' '), 'cube1')
        probe.assert_not_called()
