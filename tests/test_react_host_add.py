"""Exercise cluster expansion without calling PCS, libvirt or a physical host."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python' / 'react_bridge'))
import host_add


def definition(kind='ablestack-hci'):
    return {
        'type': kind,
        'hosts': [{'index': str(index), 'hostname': 'cube' + str(index),
                   'ablecube': '192.0.2.' + str(index), 'ablecubePn': '198.51.100.' + str(index)}
                  for index in range(1, 4)],
        'ccvm': {'ip': '192.0.2.31'},
        'mngtNic': {'cidr': '24', 'gw': '192.0.2.254', 'dns': '192.0.2.253'},
        'pcsCluster': {'hostname' + str(index): '198.51.100.' + str(index) for index in range(1, 4)},
        'iscsi_storage': 'true',
    }


class Adapter:
    def __init__(self, handler):
        self.calls = []
        self.handler = handler

    def command(self, argv, **flags):
        self.calls.append((argv, flags))
        return self.handler(argv, flags)


class HostAddTests(unittest.TestCase):
    def test_join_syncs_canonical_profile_and_uses_host_specific_registration_without_logging_it(self):
        base = definition()
        row = {'hostname': 'cube4', 'ablecube': '192.0.2.4', 'ablecubePn': '198.51.100.4',
               'scvmMngt': '192.0.2.24', 'scvm': '198.51.100.24', 'scvmCn': '203.0.113.24'}
        cluster = copy.deepcopy(base)
        cluster.update(addedHost='cube4', hostType='add')
        cluster['hosts'].append(dict(row, index='4'))
        cluster['pcsCluster']['hostname4'] = '198.51.100.4'
        profile = {'clusterConfig': cluster}
        registration = {'host': 'cube4', 'bundles': {}}
        guests = ['ccvm', 'scvm1', 'scvm2', 'scvm3']
        previous_nodes = [item['hostname'] for item in base['hosts']] + guests

        def responses(argv, _flags):
            if argv[0] == 'ip':
                return json.dumps([{'flags': ['UP'], 'addr_info': [
                    {'scope': 'global', 'local': row[key]} for key in ('ablecube', 'ablecubePn')]}])
            if argv[-1] == 'request':
                return json.dumps({'profile': profile, 'registration': registration,
                                   'previous_nodes': previous_nodes})
            if argv[0] == 'cibadmin':
                return '<configuration/>'
            if argv[0] == 'cat':
                return '{}'
            return ''

        adapter = Adapter(responses)
        with patch.object(host_add.socket, 'gethostname', return_value='cube4.example.com'), \
                patch.object(host_add, 'copy_ccvm') as copy_ccvm, \
                patch.object(host_add, 'sync_migration_keys'), patch.object(host_add, 'add_pcs_node') as join:
            result = host_add.add_host(adapter, {'existing_cluster': base, 'cluster': {
                'type': base['type'], 'new_hostname': 'cube4', 'hosts': [*base['hosts'], row],
            }})
        self.assertEqual(result['code'], 200)
        self.assertEqual(copy_ccvm.call_args.args[1], 'cube1')
        join.assert_called_once_with(adapter, 'cube1', '198.51.100.4', None, 'cube4')
        self.assertEqual([call[0][-1] for call in adapter.calls if call[0][0] == 'ping'], list(base['pcsCluster'].values()))
        issuance = next(flags for argv, flags in adapter.calls if argv[-1] == 'request')
        self.assertEqual(json.loads(issuance['stdin'])['base']['clusterConfig'], base)
        imported = next(flags for argv, flags in adapter.calls if argv[-2:] == ['--source', 'existing'])
        self.assertFalse(issuance['record'])
        self.assertFalse(imported['record'])
        self.assertEqual(json.loads(imported['stdin']), {'cluster': profile, 'registration': registration})
        synced = {flags.get('target'): json.loads(flags['stdin'])[0] for argv, flags in adapter.calls
                  if argv[-1] == host_add.SYNC_PROFILE}
        self.assertEqual(synced, {**dict.fromkeys(guests), **dict.fromkeys(['cube1', 'cube2', 'cube3', None], profile)})

    def test_missing_pcs_ip_fails_before_remote_commands(self):
        cluster = definition()
        row = dict(hostname='cube4', ablecube='192.0.2.4', ablecubePn='198.51.100.4')
        adapter = Adapter(lambda *_: '[]')
        with self.assertRaisesRegex(ValueError, host_add.NETWORK_ERROR):
            host_add.management_network(adapter, cluster, row, cluster['hosts'])
        self.assertEqual([argv[0] for argv, _ in adapter.calls], ['ip'])

    def test_vm_host_join_uses_local_gfs_and_pcs_without_copying_the_ccvm(self):
        center = {'mode': 'external', 'url': 'https://mold.example:18443', 'name': '운영 클러스터', 'registered': True}
        row = {'hostname': 'cube4', 'ablecube': '192.0.2.4', 'ablecubePn': '198.51.100.4'}
        ipmi = {'ip': '203.0.113.4', 'user': 'ipmi', 'password': 'fixture'}
        for previously_local in (False, True):
            with self.subTest(previously_local=previously_local):
                base = definition('ablestack-vm')
                if not previously_local:
                    base.update(ccvm={'ip': ''}, cloud_center=center)
                cluster = copy.deepcopy(base)
                cluster['hosts'].append(dict(row, index='4'))
                cluster['pcsCluster']['hostname4'] = row['ablecubePn']
                cluster['addedHost'] = 'cube4'
                registration = {'profile': {'clusterConfig': cluster}, 'registration': {'host': 'cube4'},
                                'previous_nodes': [host['hostname'] for host in base['hosts']]}

                def respond(argv, _flags):
                    if argv[-1] == 'request':
                        return json.dumps(registration)
                    if argv[0] == 'cat':
                        return json.dumps({'cloud_center': center, 'bootstrap': {'gfs_configure': 'true', 'ccvm': 'true'}})
                    return ''

                adapter = Adapter(respond)
                with patch.object(host_add.socket, 'gethostname', return_value='cube4'), \
                     patch.object(host_add, 'management_network', return_value=row['ablecubePn']), \
                     patch.object(host_add, 'get_cib', return_value=ET.Element('configuration')) as cib, \
                     patch.object(host_add, 'gfs_prepare', return_value='glue-gfs') as prepare, \
                     patch.object(host_add, 'add_pcs_node') as join, patch.object(host_add, 'sync_known_hosts'), \
                     patch.object(host_add, 'sync_migration_keys') as keys, patch.object(host_add, 'copy_ccvm') as copy_vm, \
                     patch.object(host_add, 'checked') as save, patch.object(host_add, 'flag') as flag:
                    result = host_add.add_host(adapter, {'existing_cluster': base, 'cluster': {
                        'type': base['type'], 'new_hostname': 'cube4', 'hosts': [*base['hosts'], row], 'ipmi': ipmi}})
                self.assertEqual(result['code'], 200)
                prepare.assert_called_once_with(adapter, 'cube1', cib.return_value, row['ablecubePn'], 'cube4', ipmi, 4)
                join.assert_called_once_with(adapter, 'cube1', row['ablecubePn'], 'glue-gfs', 'cube4')
                flag.assert_called_once_with(adapter, 'bootstrap', 'gfs_configure')
                self.assertEqual(json.loads(save.call_args.args[2][1]), center)
                keys.assert_not_called()
                copy_vm.assert_not_called()

    def test_new_pcs_node_is_added_and_retry_starts_only_the_local_node(self):
        address = '198.51.100.4'
        existing = f'nodelist.node.3.ring0_addr (str) = {address}\n'
        status = (f'<crm_mon><nodes><node name="{address}" online="true"/></nodes>'
                  '<resources><resource id="glue-dlm"><node name="198.51.100.4"/></resource>'
                  '<resource id="glue-lvmlockd"><node name="198.51.100.4"/></resource>'
                  '<resource id="glue-gfs"><node name="198.51.100.4"/></resource></resources></crm_mon>')
        for configured in ('', existing):
            with self.subTest(retry=bool(configured)):
                adapter = Adapter(lambda argv, _: configured if argv[0] == 'corosync-cmapctl' else
                                  ('<configuration/>' if argv[0] == 'cibadmin' else status))
                host_add.add_pcs_node(adapter, 'cube1', address, 'glue-gfs', 'cube4')
                commands = [argv for argv, _ in adapter.calls]
                add = ['pcs', 'cluster', 'node', 'add', address]
                self.assertEqual(add in commands, not bool(configured))
                start = commands.index(['pcs', 'cluster', 'start'])
                constraint = commands.index(['pcs', 'constraint', 'location', 'add', 'fence-cube4-avoid-self',
                                             'fence-cube4', address, '-INFINITY'])
                self.assertLess(constraint, start)
                self.assertIsNone(adapter.calls[start][1].get('target'))
                self.assertTrue(all('--all' not in argv for argv in commands))

    def test_gfs_adds_only_missing_journals(self):
        cib = ET.fromstring("""
            <configuration><resources><clone id="glue-locking-clone">
              <primitive id="glue-dlm"/><primitive id="glue-lvmlockd"/>
            </clone><clone id="glue-gfs-clone"><primitive id="glue-gfs" type="Filesystem">
              <instance_attributes><nvpair name="fstype" value="gfs2"/>
                <nvpair name="directory" value="/mnt/glue-gfs"/>
                <nvpair name="device" value="/dev/vg_glue/lv_glue"/>
              </instance_attributes>
            </primitive></clone></resources></configuration>
        """)
        for count in (3, 4):
            def responses(argv, _flags):
                return {'lvs': 'vg_glue\n', 'pvs': 'vg_glue:uuid-example:/dev/sda1\n',
                        'gfs2_edit': '\n'.join(f'File    journal{i}' for i in range(count))}.get(argv[0], '')
            adapter = Adapter(responses)
            self.assertEqual(host_add.gfs_prepare(adapter, 'cube1', cib, '198.51.100.4', 'cube4',
                                                 {'ip': '192.0.2.41', 'user': 'admin', 'password': 'sample'}, 4),
                             'glue-gfs')
            self.assertEqual(sum(argv[0] == 'gfs2_jadd' for argv, _ in adapter.calls), 4 - count)


if __name__ == '__main__':
    unittest.main()
