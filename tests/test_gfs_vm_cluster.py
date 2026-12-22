"""Simulate VM PCS bring-up and fencing through the Cockpit operations bridge."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python/react_bridge'))
import gfs_cluster
from operations import dispatch


class VmCluster:
    def __init__(self, count):
        self.hosts = [f'cube{index}' for index in range(1, count + 1)]
        self.addresses = [f'192.0.2.{index}' for index in range(1, count + 1)]
        self.pairs = dict(zip(self.hosts, self.addresses))
        self.profile = {
            'type': 'ablestack-vm',
            'hosts': [{'hostname': name, 'ablecube': addr} for name, addr in self.pairs.items()],
            'pcsCluster': {f'hostname{index}': addr for index, addr in enumerate(self.addresses, start=1)},
        }
        self.devices = [{'hostname': name, 'ipaddr': f'198.51.100.{index}', 'ipport': '623',
                         'login': 'test-user', 'passwd': 'never-log-test-password'}
                        for index, name in enumerate(self.hosts, start=1)]
        self.adapter = Mock(cluster=Mock(return_value=self.profile), props=Mock(return_value={}),
                            command=Mock(side_effect=self.command),
                            tool=Mock(side_effect=self.tool), success=Mock(side_effect=lambda response: response))
        self.commands = []
        self.actions = []
        self.authenticated = []
        self.started = False
        self.quorum = True
        self.enabled = False
        self.stonith_enabled = False
        self.offline = set()
        self.bad_ipmi = set()
        self.bad_resource = set()
        self.pcs_ready = False
        self.lvm = False
        self.configuration = ET.fromstring('<configuration><resources/><constraints/></configuration>')
        self.resources = self.configuration.find('./resources')
        self.constraints = self.configuration.find('./constraints')

    def request(self, action, **payload):
        return dispatch(self.adapter, {'path': '/api/v1/cube/gfs/manage', 'method': 'POST',
                                       'body': {'action': action, **payload}})

    def status_xml(self):
        if not self.started:
            raise RuntimeError('fixture: cluster inactive')
        self.pcs_ready = self.quorum and not self.offline
        crm = ET.Element('crm_mon')
        summary = ET.SubElement(crm, 'summary')
        ET.SubElement(summary, 'current_dc', present='true', with_quorum=str(self.quorum).lower())
        ET.SubElement(summary, 'cluster_options', {'stonith-enabled': str(self.stonith_enabled).lower()})
        nodes = ET.SubElement(crm, 'nodes')
        output = ET.SubElement(crm, 'resources')
        for address in self.addresses:
            ET.SubElement(nodes, 'node', name=address, online=str(address not in self.offline).lower())
        for resource in self.resources.findall('./primitive'):
            identifier = resource.get('id')
            owner = gfs_cluster.attributes(resource)['pcmk_host_list']
            avoid_owner = any(item.get('rsc') == identifier for item in self.constraints)
            eligible = [node for node in self.addresses if not avoid_owner or node != owner]
            running = ET.SubElement(output, 'resource', id=identifier, role='Started',
                                    failed=str(identifier in self.bad_resource).lower())
            ET.SubElement(running, 'node', name=eligible[0])
        for locking in self.resources.findall('./clone/group/primitive'):
            for address in self.addresses:
                running = ET.SubElement(output, 'resource', id=locking.get('id'), role='Started')
                ET.SubElement(running, 'node', name=address)
        return ET.tostring(crm, encoding='unicode')

    def command(self, argv, **options):
        self.commands.append((argv, options))
        if argv == ['pcs', 'status', 'xml']:
            return self.status_xml()
        if argv == ['pcs', 'cluster', 'config']:
            raise RuntimeError('fixture: no existing PCS config')
        if argv[:3] == ['pcs', 'host', 'auth']:
            self.authenticated.append(argv[3])
        elif argv[:3] == ['pcs', 'cluster', 'setup']:
            assert self.authenticated == self.addresses
            assert argv[3:5] == ['cloudcenter_cluster', '--start']
            assert argv[5:5 + len(self.hosts)] == self.addresses
            assert ('wait_for_all=1' in argv) == (len(self.hosts) > 1)
            self.started = True
        elif argv[:3] == ['pcs', 'cluster', 'enable']:
            assert self.pcs_ready
            self.enabled = True
        elif argv[0] == 'fence_ipmilan':
            assert self.pcs_ready
            assert argv[-1] == '--action=status' and options['record'] is False
            device = next(device for device in self.devices if '--ip=' + device['ipaddr'] in argv)
            assert (options['target'] == device['hostname']) == (len(self.hosts) == 1)
            if device['hostname'] in self.bad_ipmi:
                raise RuntimeError('IPMI authentication failed: ' + device['passwd'])
        elif argv[:3] in (['pcs', 'stonith', 'create'], ['pcs', 'stonith', 'update']):
            assert options['record'] is False
            resource = self.resources.find(f"./primitive[@id='{argv[3]}']")
            if argv[2] == 'create':
                assert resource is None, argv[3]
                resource = ET.SubElement(self.resources, 'primitive', {'id': argv[3], 'class': 'stonith', 'type': argv[4]})
                fields = argv[5:]
            else:
                assert resource is not None, argv[3]
                resource.remove(resource.find('./instance_attributes'))
                fields = argv[4:]
            attributes = ET.SubElement(resource, 'instance_attributes')
            for field in fields:
                key, value = field.split('=', 1)
                ET.SubElement(attributes, 'nvpair', name=key, value=value)
        elif argv[:4] == ['pcs', 'constraint', 'location', 'add']:
            ET.SubElement(self.constraints, 'rsc_location', id=argv[4], rsc=argv[5], node=argv[6], score=argv[7])
        elif argv[:3] == ['pcs', 'property', 'set']:
            self.stonith_enabled = 'stonith-enabled=true' in argv
        elif argv[:3] == ['pcs', 'resource', 'create']:
            assert self.lvm
            group = self.resources.find("./group[@id='glue-locking']")
            if group is None:
                group = ET.SubElement(self.resources, 'group', id='glue-locking')
            ET.SubElement(group, 'primitive', id=argv[3])
        elif argv[:3] == ['pcs', 'resource', 'clone']:
            group = self.resources.find("./group[@id='glue-locking']")
            self.resources.remove(group)
            ET.SubElement(self.resources, 'clone', id='glue-locking-clone').append(group)
        elif argv[0] == 'cibadmin':
            assert options['record'] is False
            return ET.tostring(self.configuration, encoding='unicode')
        elif argv[0] not in ('systemctl', 'chpasswd'):
            raise AssertionError(f'unexpected simulated command {argv!r}')
        return ''

    def tool(self, name, args, **kwargs):
        self.actions.append(args[0])
        if args[0] == '--modify-lvm-conf':
            assert all(self.configuration.find(f"./resources/primitive[@id='fence-{host}']") is not None
                       for host in self.hosts)
            self.lvm = True
        elif args[0] == '--create-gfs':
            assert self.lvm
            assert args[args.index('--journal-nums') + 1] == str(len(self.hosts) + 1)
        else:
            raise AssertionError(f'unexpected simulated tool {name!r} {args!r}')
        return {'code': 200}


class VmPcsWorkflowTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(gfs_cluster, 'time', Mock(monotonic=Mock(side_effect=range(0, 2000, 30))))
        clock.start()
        self.addCleanup(clock.stop)

    def test_one_two_and_three_nodes_start_pcs_validate_fencing_then_create(self):
        for external in (False, True):
            for count in (1, 2, 3):
                with self.subTest(nodes=count, external=external):
                    case = VmCluster(count)
                    if external:
                        case.adapter.props.return_value['cloud_center'] = {
                            'mode': 'external', 'url': 'https://mold.example:18443',
                        }
                    case.request('init-pcs-cluster', disks=['/dev/mock-a', '/dev/mock-b'])
                    self.assertTrue(case.enabled)
                    case.request('configure-stonith', stonith=list(reversed(case.devices)))
                    case.request('create-gfs', disks=['/dev/mock-a', '/dev/mock-b'])
                    self.assertEqual(len(case.constraints), count if count > 1 else 0)
                    self.assertIn('--create-gfs', case.actions)
                    self.assertFalse(any('destroy' in argv for argv, _ in case.commands))

    def test_two_and_three_nodes_fail_at_pcs_before_ipmi_when_a_member_is_offline(self):
        for count in (2, 3):
            with self.subTest(nodes=count):
                case = VmCluster(count)
                case.offline.add(case.addresses[-1])
                with self.assertRaisesRegex(RuntimeError, case.hosts[-1] + ' 호스트의 Pacemaker 온라인 상태'):
                    case.request('init-pcs-cluster')
                self.assertFalse(any(argv[0] == 'fence_ipmilan' for argv, _ in case.commands))
                self.assertNotIn('--create-gfs', case.actions)

    def test_ipmi_authentication_failure_blocks_creation_and_retry_reuses_registered_fence(self):
        for count in (1, 2, 3):
            with self.subTest(nodes=count):
                case = VmCluster(count)
                name = case.hosts[-1]
                case.request('init-pcs-cluster')
                case.bad_ipmi.add(name)
                with self.assertRaisesRegex(RuntimeError, f'{name} 호스트의 IPMI 인증') as failure:
                    case.request('configure-stonith', stonith=case.devices)
                self.assertNotIn('never-log-test-password', str(failure.exception))
                with self.assertRaisesRegex(RuntimeError, f'{name} 호스트'):
                    case.request('create-gfs', disks=['/dev/mock-a'])
                self.assertNotIn('--create-gfs', case.actions)
                case.bad_ipmi.clear()
                case.request('init-pcs-cluster')
                case.request('configure-stonith', stonith=case.devices)
                case.request('create-gfs', disks=['/dev/mock-a'])
                self.assertEqual(sum(argv[:3] == ['pcs', 'cluster', 'setup'] for argv, _ in case.commands), 1)
                self.assertEqual(sum(argv[:3] == ['pcs', 'stonith', 'create'] for argv, _ in case.commands), count)

    def test_backend_rechecks_runtime_fence_before_invoking_the_gfs_tool(self):
        case = VmCluster(3)
        case.request('init-pcs-cluster')
        case.request('configure-stonith', stonith=case.devices)
        case.bad_resource.add('fence-cube3')
        with self.assertRaisesRegex(RuntimeError, 'cube3 호스트 · Pacemaker에서 펜싱 리소스 실패'):
            case.request('create-gfs', disks=['/dev/mock-a'])
        self.assertNotIn('--create-gfs', case.actions)

    def test_missing_or_duplicate_fence_configuration_is_rejected(self):
        case = VmCluster(3)
        with self.assertRaisesRegex(ValueError, 'cube3 호스트의 펜싱'):
            case.request('configure-stonith', stonith=case.devices[:2])
        duplicates = copy.deepcopy(case.devices)
        duplicates[2]['ipaddr'] = duplicates[1]['ipaddr']
        with self.assertRaisesRegex(ValueError, 'cube3 호스트의 IPMI 주소 및 포트'):
            case.request('configure-stonith', stonith=duplicates)
        self.assertEqual(case.commands, [])


if __name__ == '__main__':
    unittest.main()
