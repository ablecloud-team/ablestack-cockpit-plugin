"""Exercise HCI add-on preflight, provisioning, and recovery with fixture LUNs."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python/react_bridge'), str(ROOT / 'python/gfs')]
import hci_gfs as hci
import hci_luns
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
