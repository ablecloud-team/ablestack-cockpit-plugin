"""Exercise the React adapter with fixture collectors; no VM or license files are modified."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('react_bridge', REPO / 'python/react_bridge/bridge.py')
bridge = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge
spec.loader.exec_module(bridge)


class ReactBridgeTests(unittest.TestCase):
    def test_version_endpoint_returns_os_despite_an_optional_rpm_query_failure(self):
        import system_version
        with patch.object(system_version, 'os_version', return_value='ABLESTACK Europa'), \
             patch.object(bridge, 'command', side_effect=[
                 '5.14.0-fixture\n', RuntimeError('RPM query failed'), '4.23.0.0\tMold.Europa.202611251209.1\n',
             ]):
            result = self.request('/api/v1/version')
        self.assertEqual(result['os_version'], 'ABLESTACK Europa')
        self.assertEqual(result['mold_version'], '4.23.0.0-Mold.Europa.202611251209')
        self.assertEqual(result['errors'], {'cockpit_version': 'RPM query failed'})

    def test_disk_initialization_uses_local_helper_and_requires_a_write_request(self):
        from operations import should_queue, dispatch
        with patch.object(bridge,'tool',return_value={'code':200,'disks':[]}) as tool:
            self.request('/api/v1/cube/disk/initialize')
        tool.assert_called_once_with('disk/disk_initialize.py',['list'])
        body={'confirmation':'확인했습니다','devices':[{'path':'/dev/sdb','identity':'fixture'}]}
        with patch.object(bridge,'tool',return_value={'code':200,'success':True,'results':[]}) as tool:
            dispatch(bridge,{'path':'/api/v1/cube/disk/initialize','body':body,'method':'POST'})
        self.assertEqual(tool.call_args.args,('disk/disk_initialize.py',['initialize']))
        self.assertEqual(json.loads(tool.call_args.kwargs['stdin']),body)
        self.assertTrue(should_queue({'path':'/api/v1/cube/disk/initialize','method':'POST','body':body}))

    def test_update_credentials_bypass_persistent_task_queue_and_use_stdin(self):
        credentials = {'username': 'admin', 'password': 'private-update-password'}
        request = {'path': '/api/v1/cube/version/update', 'method': 'POST',
                   'body': {'action': 'run', 'mount_path': '/mnt/iso', 'update_type': 'packages',
                            'mold_credentials': credentials}}
        from operations import should_queue
        self.assertFalse(should_queue(request))
        with patch.object(bridge, 'tool', return_value={'code': 200}) as tool:
            bridge.route(request)
        self.assertIn('--credentials-stdin', tool.call_args.args[1])
        self.assertNotIn('private-update-password', str(tool.call_args.args))
        self.assertEqual(json.loads(tool.call_args.kwargs['stdin']), credentials)

    def request(self, path, body=None, method='GET'):
        return bridge.route({'path': path, 'method': method, 'body': body or {}})

    def test_glue_card_requires_manual_intent_and_all_ceph_flags(self):
        health = {'cluster_status': 'HEALTH_WARN', 'maintenance_status': True,
                  'json_raw': {'health': {'checks': {'OSD_DOWN': {'summary': {'message': 'osd.1 is down'}}}}}}
        for reads, expected in (([RuntimeError('key not found')], False),
                                (['false'], False),
                                (['true', '{"flags":"noout"}'], False),
                                (['true', '{"flags":"noout,nobackfill,norecover"}'], True)):
            with self.subTest(reads=reads), patch.object(bridge, 'command', side_effect=reads), \
                 patch.object(bridge, 'tool', return_value={'code': 200, 'val': health}):
                result = self.request('/api/v1/cube/gluecluster/status')
            self.assertEqual(result, {**health, 'ui_maintenance_active': expected})

    def test_only_manual_glue_enable_records_ui_intent_and_successful_disable_clears_it(self):
        from operations import dispatch
        from storage_maintenance import UI_MAINTENANCE_KEY
        request = {'path': '/api/v1/cube/gluecluster/update', 'method': 'POST'}
        cases = [
            ({'action': 'set_noout', 'source': 'manual'}, 'true'),
            ({'action': 'set_noout', 'source': 'auto_shutdown'}, None),
            ({'action': 'set_noout'}, None),
            ({'action': 'unset_noout', 'source': 'manual'}, 'false'),
        ]
        with patch.object(bridge, 'tool', return_value={'code': 200}) as tool, patch.object(bridge, 'command') as command:
            for body, expected in cases:
                with self.subTest(body=body):
                    command.reset_mock()
                    dispatch(bridge, dict(request, body=body))
                    tool.assert_called_with('scc_status/scc_status_update.py', [body['action']], target=None, timeout=3600)
                    if expected is None:
                        command.assert_not_called()
                    else:
                        command.assert_called_once_with(['ceph', 'config-key', 'set', UI_MAINTENANCE_KEY, expected], timeout=10)

        with patch.object(bridge, 'tool', return_value={'code': 500, 'val': 'Ceph error'}), \
             patch.object(bridge, 'command') as command:
            for action in ('set_noout', 'unset_noout'):
                with self.assertRaisesRegex(RuntimeError, 'Ceph error'):
                    dispatch(bridge, dict(request, body={'action': action, 'source': 'manual'}))
            command.assert_not_called()

    def test_vm_reads_use_existing_collector(self):
        with patch.object(bridge, 'command', side_effect=['scvm\n', 'shut off\n']), \
             patch.object(bridge, 'tool', return_value={'code': 200, 'val': {'scvm_status': 'HEALTH_ERR', 'cpu': '8'}}) as tool:
            response = self.request('/api/v1/cube/scvm/status')
        self.assertEqual(response['data'], {'scvm_status': 'shut off', 'cpu': '8'})
        tool.assert_called_once_with('scvm_status/scvm_status_detail.py', ['detail'])

    def test_scvm_redeployment_requires_confirmed_absence(self):
        path = '/api/v1/cube/scvm/status'
        for backup in (None, Path('scvm.xml')):
            with self.subTest(backup=backup), patch.object(bridge, 'command', return_value='another-vm\n'), \
                 patch.object(bridge, 'tool') as tool, patch.object(bridge, 'saved_scvm_xml', return_value=backup):
                self.assertEqual(self.request(path)['data'],
                                 {'scvm_status': 'not deployed', 'restore_available': backup is not None})
            tool.assert_not_called()
        with patch.object(bridge, 'command', side_effect=RuntimeError('libvirt unavailable')), \
             patch.object(bridge, 'saved_scvm_xml') as saved, self.assertRaisesRegex(RuntimeError, 'libvirt unavailable'):
            self.request(path)
        saved.assert_not_called()

    def test_license_status_preserves_active_license_with_empty_oem(self):
        response = {'code': '200', 'val': {'status': 'active', 'oem': None, 'expired': '9999-12-31'}}
        with patch.object(bridge, 'tool', return_value=response) as tool:
            self.assertEqual(self.request('/api/v1/cube/license', {'action': 'status'}, 'POST'), response)
        tool.assert_called_once_with('license/register_license.py', ['--status'])

    def test_license_flags_use_validated_status_and_default_oem(self):
        with patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active', 'oem': None}}), \
             patch.object(bridge, 'tool', return_value={'code': 200}) as tool:
            bridge.sync_license_flags()
        calls = [call.args[1] for call in tool.call_args_list]
        self.assertEqual(calls, [
            ['update', '--depth1', 'license', '--depth2', 'status', '--value', 'true'],
            ['update', '--depth1', 'license', '--depth2', 'type', '--value', 'ablestack'],
        ])

    def test_expired_license_cannot_be_activated_by_request_payload(self):
        with patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'inactive'}}), \
             patch.object(bridge, 'tool', return_value={'code': 200}) as tool:
            self.request('/api/v1/cube/system/config', {'action': 'update', 'depth1': 'license', 'depth2': 'status', 'value': 'true'}, 'POST')
        self.assertEqual(tool.call_args_list[0].args[1][-1], 'false')

    def test_license_query_error_does_not_change_saved_registration_flags(self):
        with patch.object(bridge, 'license_status', return_value={'code': 500, 'val': '라이선스 조회 실패'}), \
             patch.object(bridge, 'tool') as tool, self.assertRaisesRegex(RuntimeError, '라이선스 조회 실패'):
            bridge.sync_license_flags()
        tool.assert_not_called()

    def test_license_query_error_is_not_classified_as_missing_registration(self):
        with patch.object(bridge, 'cluster', return_value={}), patch.object(bridge, 'props', return_value={}), \
             patch.object(bridge, 'license_status', return_value={'code': 500, 'val': '라이선스 조회 실패'}), \
             self.assertRaisesRegex(RuntimeError, '라이선스 조회 실패'):
            bridge.deployment_status()

    def test_long_operations_are_detached_instead_of_running_in_the_request(self):
        with patch('tasks.start', return_value={'job_id': 'a' * 32}) as start, patch.object(bridge, 'tool') as tool:
            response = self.request('/api/v1/cube/scvm/lifecycle', {'action': 'delete'}, 'POST')
        self.assertEqual(response, {'code': 202, 'bridge_job': 'a' * 32})
        start.assert_called_once()
        tool.assert_not_called()

    def test_license_registration_rejects_path_traversal(self):
        with patch.object(bridge, 'tool') as tool, self.assertRaises(ValueError):
            self.request('/api/v1/cube/license', {'action': 'register', 'original_filename': '../../other', 'license_content': 'content'}, 'POST')
        tool.assert_not_called()

    def test_license_registration_reuses_current_validation_tool(self):
        with patch.object(bridge, 'tool', return_value={'code': 200}) as tool:
            self.request('/api/v1/cube/license', {'action': 'register', 'original_filename': 'license.dat', 'license_content': 'encoded'}, 'POST')
        tool.assert_called_once_with('license/register_license.py', ['--license-content', 'encoded', '--original-filename', 'license.dat'])

    def test_remote_collection_still_uses_cube_agent(self):
        client = Mock()
        client.execute.return_value = subprocess.CompletedProcess([], 0, b'[]', b'')
        module = types.ModuleType('client')
        module.Client = lambda: client
        with patch.dict(sys.modules, {'client': module}):
            self.assertEqual(bridge.command(['python3', 'collector.py'], target='cube2'), '[]')
        client.execute.assert_called_once_with('cube2', ['python3', 'collector.py'], timeout=120, stdin=None)

    def test_ccvm_is_collected_from_actual_running_host(self):
        infrastructure = {'code': 200, 'val': {'ccvm_running_node': 'cube2'}}
        with patch.object(bridge, 'cluster', return_value={'type': 'ablestack-hci'}), \
             patch.object(bridge, 'pcs_status', return_value=infrastructure), \
             patch.object(bridge, 'tool', return_value=[{'Name': 'ccvm', 'State': 'running'}]) as tool:
            self.assertEqual(bridge.cloud_vm_status()['data']['State'], 'running')
        tool.assert_called_once_with('host/virshlist.py', target='cube2')

    def test_ccvm_registered_with_pcs_can_be_stopped_without_a_local_domain(self):
        for role, expected in [('Stopped', 'shut off'), ('', 'not deployed')]:
            infrastructure = {'code': 200, 'val': {'ccvm_role': role, 'ccvm_running_node': ''}}
            with self.subTest(role=role), \
                 patch.object(bridge, 'cluster', return_value={'type': 'ablestack-hci'}), \
                 patch.object(bridge, 'pcs_status', return_value=infrastructure), \
                 patch.object(bridge, 'tool', return_value={'code': 200, 'data': []}):
                self.assertEqual(bridge.cloud_vm_status()['data']['State'], expected)

    def test_removed_ccvm_never_keeps_a_cached_running_state(self):
        with patch.object(bridge, 'cluster', return_value={'type': 'ablestack-standalone'}), \
             patch.object(bridge, 'tool', return_value={'code': 200, 'data': []}):
            self.assertEqual(bridge.cloud_vm_status()['data']['State'], 'not deployed')

    def test_collector_failure_is_not_reported_as_a_deleted_vm(self):
        with patch.object(bridge, 'cluster', return_value={'type': 'ablestack-standalone'}), \
             patch.object(bridge, 'tool', return_value={'code': 500, 'message': 'libvirt connection failed'}), \
             self.assertRaisesRegex(RuntimeError, 'libvirt connection failed'):
            bridge.cloud_vm_status()

    def test_known_standalone_collector_missing_vm_response(self):
        with patch.object(bridge, 'cluster', return_value={'type': 'ablestack-standalone'}), \
             patch.object(bridge, 'tool', return_value={'code': 500, 'message': 'The CloudCenter VM has not been created.'}):
            self.assertEqual(bridge.cloud_vm_status()['data']['State'], 'not deployed')

    def test_libvirt_query_failure_is_not_reported_as_absent(self):
        with patch.object(bridge, 'command', side_effect=RuntimeError('libvirt unavailable')), \
             self.assertRaisesRegex(RuntimeError, 'libvirt unavailable'):
            bridge.vm_state('scvm')
        with patch.object(bridge, 'command', return_value='another-vm\n'):
            self.assertEqual(bridge.vm_state('scvm'), 'not deployed')

    def test_gfs_collectors_have_no_nonexistent_status_argument(self):
        with patch.object(bridge, 'tool', return_value={'code': 200}) as tool:
            self.request('/api/v1/cube/gfs/resource/status')
            self.request('/api/v1/cube/gfs/disk/status')
        self.assertEqual([call.args for call in tool.call_args_list], [('gfs/gfs_resource_status.py',), ('gfs/gfs_disk_status.py',)])

    def test_json_collector_output_can_include_progress_before_result(self):
        self.assertEqual(bridge.parse_output('stage complete\n{\n "code": 200, "val": {"state": "running"}\n}\n'),
                         {'code': 200, 'val': {'state': 'running'}})

    def test_dashboard_stage_uses_current_pcs_and_bootstrap_status(self):
        config = {'type': 'ablestack-hci', 'hosts': [{'hostname': 'cube1'}]}
        settings = {'bootstrap': {'scvm': 'true', 'ccvm': 'false'}}
        with patch.object(bridge, 'cluster', return_value=config), patch.object(bridge, 'props', return_value=settings), \
             patch.object(bridge, 'configuration_prepared', return_value=True), \
             patch.object(bridge, 'license_status', return_value={'code': '200', 'val': {'status': 'active'}}), \
             patch.object(bridge, 'vm_state', return_value='running'), \
             patch.object(bridge, 'pcs_status', return_value={'code': 200, 'val': {'ccvm_running_node': 'cube2'}}):
            response = bridge.deployment_status()['data']
        self.assertEqual(response['stage'], 'cloud_center_configure')
        self.assertEqual(response['raw']['ccvm_status'], 'running')
        self.assertIn('configure_cloud_vm', response['available_actions'])

    def test_external_center_stage_and_link_ignore_local_ccvm_and_wall(self):
        url = 'https://mold.example.test:18443/client'
        config = {'type': 'ablestack-hci', 'hosts': [{'hostname': 'cube1'}]}
        for registered in (False, True):
            settings = {'bootstrap': {'scvm': 'true', 'ccvm': 'true'}, 'monitoring': {'wall': 'true'},
                        'cloud_center': {'mode': 'external', 'url': url, 'name': '운영 클러스터', 'registered': registered}}
            with self.subTest(registered=registered), patch.object(bridge, 'cluster', return_value=config), \
                 patch.object(bridge, 'props', return_value=settings), \
                 patch.object(bridge, 'configuration_prepared', return_value=True), \
                 patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
                 patch.object(bridge, 'vm_inventory', return_value={'cube1': 'running'}) as inventory, \
                 patch.object(bridge, 'tool', return_value={'code': 200, 'val': {'cluster_status': 'HEALTH_OK'}}), \
                 patch.object(bridge, 'vm_query') as query, patch.object(bridge, 'pcs_status') as pcs:
                response = self.request('/api/v1/cube/deploy/status')['data']
                self.assertEqual(response['stage'], 'monitoring_center_configure' if registered else 'external_cloud_center_register')
                self.assertEqual(response['cloud_center'], settings['cloud_center'])
                self.assertFalse(response['polling']['cloud_vm']['enabled'])
                self.assertFalse(response['polling']['cloud_cluster']['enabled'])
                self.assertEqual(response['raw']['ccvm_bootstrap_status'], 'false')
                self.assertEqual(response['raw']['wall_monitoring_status'], 'false')
                self.assertEqual('register_external_cloud_center' in response['available_actions'], not registered)
                self.assertFalse({'deploy_cloud_vm', 'configure_cloud_vm'}.intersection(response['available_actions']))
                self.assertEqual('configure_monitoring' in response['available_actions'], registered)
                self.assertIn('open_cloud_center', response['available_actions'])
                self.assertIn('open_monitoring_center', response['available_actions'])
                self.assertEqual(self.request('/api/v1/cube/url?option=cloudCenter')['val']['cloudCenter'], url)
                self.assertEqual(self.request('/api/v1/cube/url?option=wallCenter')['val']['wallCenter'],
                                 'https://mold.example.test:18081')
                self.assertEqual(self.request('/api/v1/cube/ccvm/status')['data']['State'], 'external')
                self.assertTrue(self.request('/api/v1/cube/infrastructure/status')['val']['external'])
                inventory.assert_called_once_with(bridge, config, 'scvm')
                query.assert_not_called()
                pcs.assert_not_called()

    def test_vm_external_center_preserves_local_storage_cluster_and_waits_for_gfs(self):
        url = 'https://mold.example.test:18443'
        config = {'type': 'ablestack-vm', 'hosts': [{'hostname': 'cube1'}, {'hostname': 'cube2'}]}
        infrastructure = {'code': 200, 'val': {'health': 'ok', 'fencing': {'enabled': True}}}
        for gfs, registered, stage in ((False, False, 'gfs_storage_configure'),
                                       (True, False, 'external_cloud_center_register'), (True, True, 'monitoring_center_configure')):
            settings = {'bootstrap': {'gfs_configure': str(gfs).lower(), 'ccvm': 'true'},
                        'cloud_center': {'mode': 'external', 'url': url, 'registered': registered}}
            with self.subTest(gfs=gfs, registered=registered), patch.object(bridge, 'cluster', return_value=config), \
                 patch.object(bridge, 'props', return_value=settings), \
                 patch.object(bridge, 'configuration_prepared', return_value=True), \
                 patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
                 patch.object(bridge, 'pcs_status', return_value=infrastructure) as pcs, \
                 patch.object(bridge, 'vm_query') as ccvm, patch.object(bridge, 'vm_inventory') as scvms:
                response = self.request('/api/v1/cube/deploy/status')['data']
                self.assertEqual(response['stage'], stage)
                self.assertEqual(response['raw']['cc_status'], 'HEALTH_OK')
                for name in ('cloud_cluster', 'gfs_resource', 'gfs_disk'):
                    self.assertTrue(response['polling'][name]['enabled'])
                self.assertFalse(response['polling']['cloud_vm']['enabled'])
                self.assertFalse({'deploy_cloud_vm', 'configure_cloud_vm'} & set(response['available_actions']))
                self.assertEqual('configure_monitoring' in response['available_actions'], gfs and registered)
                self.assertIn('open_monitoring_center', response['available_actions'])
                self.assertEqual(self.request('/api/v1/cube/url?option=cloudCenter')['val']['cloudCenter'], url)
                self.assertEqual(self.request('/api/v1/cube/infrastructure/status'), infrastructure)
                self.assertTrue(all(call.kwargs == {'storage_only': True} for call in pcs.call_args_list))
                ccvm.assert_not_called()
                scvms.assert_not_called()

    def test_security_patch_is_offered_only_after_center_and_monitoring_configuration(self):
        for kind in ('ablestack-hci', 'ablestack-hci-filesystem', 'powerflex', 'ablestack-vm', 'ablestack-standalone'):
            for monitoring, ccvm, expected in (('', 'true', False), ('false', 'true', False),
                                               ('true', 'false', False), ('true', 'true', True)):
                settings = {'bootstrap': {'scvm': 'true', 'ccvm': ccvm, 'gfs_configure': 'true', 'local_configure': 'true'},
                            'monitoring': {'wall': monitoring}}
                with self.subTest(kind=kind, monitoring=monitoring, ccvm=ccvm), \
                     patch.object(bridge, 'cluster', return_value={'type': kind}), \
                     patch.object(bridge, 'props', return_value=settings), \
                     patch.object(bridge, 'configuration_prepared', return_value=True), \
                     patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
                     patch.object(bridge, 'vm_state', return_value='running'), \
                     patch.object(bridge, 'pcs_status', return_value={'code': 200, 'val': {'ccvm_running_node': 'cube1'}}), \
                     patch.object(bridge, 'ccvm_evidence', return_value={}), \
                     patch.object(bridge, 'tool', return_value={'code': 200, 'val': {'cluster_status': 'HEALTH_OK'}}):
                    actions = bridge.deployment_status()['data']['available_actions']
                self.assertEqual('run_security_patch' in actions, expected)
                self.assertEqual('configure_monitoring' in actions, ccvm == 'true' and monitoring != 'true')

    def test_status_queries_preserve_completed_configuration_even_when_preparation_check_fails(self):
        settings = {'bootstrap': {'scvm': 'true', 'ccvm': 'true', 'gfs_configure': 'true', 'local_configure': 'true'},
                    'monitoring': {'wall': 'true'}, 'license': {'status': 'true'}}
        for prepared in (True, False):
            with self.subTest(prepared=prepared), tempfile.TemporaryDirectory() as directory:
                properties = Path(directory)
                profile = {'clusterConfig': {'type': 'ablestack-hci', 'hosts': [{'hostname': 'production1'}]}}
                cluster_file, status_file = properties / 'cluster.json', properties / 'ablestack.json'
                cluster_file.write_text(json.dumps(profile))
                status_file.write_text(json.dumps(settings))
                before = (cluster_file.read_bytes(), status_file.read_bytes())
                with patch.object(bridge, 'PROPERTIES', properties), \
                     patch.object(bridge, 'configuration_prepared', return_value=prepared), \
                     patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
                     patch.object(bridge, 'vm_state', return_value='running'), \
                     patch.object(bridge, 'pcs_status', return_value={'code': 200, 'val': {'health': 'ok', 'ccvm_running_node': 'production1'}}), \
                     patch.object(bridge, 'ccvm_evidence', return_value={}), \
                     patch.object(bridge, 'tool', return_value={'code': 200, 'val': {'cluster_status': 'HEALTH_OK'}}) as tool:
                    for _ in range(2):
                        response = bridge.deployment_status()['data']
                        for key in ('scvm_bootstrap_status', 'ccvm_bootstrap_status', 'wall_monitoring_status'):
                            self.assertEqual(response['raw'][key], 'true')
                        if prepared:
                            self.assertEqual(response['stage'], 'ready')
                self.assertEqual((cluster_file.read_bytes(), status_file.read_bytes()), before)
                self.assertTrue(all('update' not in call.args for call in tool.call_args_list))

    def test_unreachable_pcs_does_not_suggest_deploying_a_duplicate_ccvm(self):
        with patch.object(bridge, 'cluster', return_value={'type': 'ablestack-hci'}), \
             patch.object(bridge, 'props', return_value={'bootstrap': {'scvm': 'true', 'ccvm': 'false'}}), \
             patch.object(bridge, 'configuration_prepared', return_value=True), \
             patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
             patch.object(bridge, 'vm_state', side_effect=['running', 'not deployed']), \
             patch.object(bridge, 'pcs_status', side_effect=RuntimeError('agent unavailable')):
            response = bridge.deployment_status()['data']
        self.assertEqual(response['stage'], 'status_unavailable')
        self.assertTrue(response['warnings'])
        self.assertNotIn('deploy_cloud_vm', response['available_actions'])

    def test_first_install_follows_the_product_steps_with_packaged_defaults(self):
        import socket
        from copy import deepcopy
        local = socket.gethostname()
        defaults = json.loads((REPO / 'tools/properties/ablestack.json').read_text())
        for kind, nodes, storage_step in (('ablestack-hci', 3, None),
                                          ('ablestack-hci-filesystem', 3, 'gfs_configure'),
                                          ('ablestack-vm', 1, 'gfs_configure'),
                                          ('ablestack-vm', 2, 'gfs_configure'),
                                          ('ablestack-vm', 3, 'gfs_configure'),
                                          ('ablestack-standalone', 1, 'local_configure')):
            with self.subTest(kind=kind, nodes=nodes):
                names = [local, *(f'cube{i}' for i in range(2, nodes + 1))]
                profile = {'type': kind, 'hosts': [{'hostname': host} for host in names]}
                settings = deepcopy(defaults)
                inventory = dict.fromkeys(names, 'not deployed')
                with patch.object(bridge, 'cluster', return_value=profile), \
                     patch.object(bridge, 'props', return_value=settings), \
                     patch.object(bridge, 'configuration_prepared', return_value=False) as prepared, \
                     patch.object(bridge, 'license_status', return_value={'code': 404}) as license_status, \
                     patch.object(bridge, 'vm_inventory', return_value=inventory), \
                     patch.object(bridge, 'vm_state', return_value='not deployed') as vm_state, \
                     patch.object(bridge, 'pcs_status', return_value={'code': 400}), \
                     patch.object(bridge, 'ccvm_evidence', return_value={}), \
                     patch.object(bridge, 'tool', return_value={'code': 200, 'val': {'cluster_status': 'HEALTH_OK'}}):
                    self.assertEqual(bridge.deployment_status()['data']['stage'], 'license_register')
                    license_status.return_value = {'code': 200, 'val': {'status': 'active'}}
                    self.assertEqual(bridge.deployment_status()['data']['stage'], 'cluster_config_prepare')
                    prepared.return_value = True
                    if kind.startswith('ablestack-hci'):
                        self.assertEqual(bridge.deployment_status()['data']['stage'], 'storage_vm_deploy')
                        self.assertIn('deploy_storage_vm', bridge.deployment_status()['data']['available_actions'])
                        inventory.update(dict.fromkeys(names, 'running'))
                        self.assertIn('configure_storage_vm', bridge.deployment_status()['data']['available_actions'])
                        settings['bootstrap']['scvm'] = 'true'
                    if storage_step:
                        self.assertIn('configure_' + storage_step.split('_')[0] + '_storage',
                                      bridge.deployment_status()['data']['available_actions'])
                        settings['bootstrap'][storage_step] = 'true'
                    inventory.update(dict.fromkeys(names, 'not deployed' if not kind.startswith('ablestack-hci') else 'running'))
                    # CCVM and SCVM registries are independent across the same hosts.
                    with patch.object(bridge, 'vm_inventory', side_effect=lambda a, p, vm: inventory if vm == 'scvm'
                                      else dict.fromkeys(names, vm_state.return_value)):
                        self.assertIn('deploy_cloud_vm', bridge.deployment_status()['data']['available_actions'])
                        vm_state.return_value = 'running'
                        self.assertIn('configure_cloud_vm', bridge.deployment_status()['data']['available_actions'])
                        settings['bootstrap']['ccvm'] = 'true'
                        self.assertIn('configure_monitoring', bridge.deployment_status()['data']['available_actions'])
                        settings['monitoring']['wall'] = 'true'
                        self.assertIn('open_monitoring_center', bridge.deployment_status()['data']['available_actions'])

    def center_status(self, scvms, *, flags=None, ccvm='running', glue=None, guests_fresh=False, cloud=None):
        import socket
        local = socket.gethostname()
        inventory = dict(zip([local, 'cube2', 'cube3'], scvms))
        profile = {'type': 'ablestack-hci', 'hosts': [{'hostname': host} for host in inventory]}
        settings = flags or {'bootstrap': {'scvm': 'true', 'ccvm': 'true'}, 'monitoring': {'wall': 'true'}}
        before = json.dumps(settings)
        pcs = {'running': {'ccvm_running_node': 'cube1'}, 'shut off': {'ccvm_role': 'Stopped'}}.get(ccvm, {})
        with patch.object(bridge, 'cluster', return_value=profile), \
             patch.object(bridge, 'props', return_value=settings), \
             patch.object(bridge, 'configuration_prepared', return_value=True), \
             patch.object(bridge, 'license_status', return_value={'code': 200, 'val': {'status': 'active'}}), \
             patch.object(bridge, 'vm_inventory', side_effect=lambda a, p, kind: inventory if kind == 'scvm' else {local: ccvm}), \
             patch.object(bridge, 'vm_state', return_value=ccvm), \
             patch.object(bridge, 'pcs_status', return_value={'code': 200, 'val': pcs}), \
             patch.object(bridge, 'fresh_scvms', return_value=guests_fresh), \
             patch.object(bridge, 'ready_scvms', return_value=guests_fresh), \
             patch.object(bridge, 'ccvm_evidence', return_value=cloud or {}), \
             patch.object(bridge, 'tool', return_value={'code': 200, 'val': glue or {}}) as tool:
            result = bridge.deployment_status()['data']
        self.assertEqual(json.dumps(settings), before)
        self.assertTrue(all(call.args[0] == 'scc_status/scc_status_detail.py' for call in tool.call_args_list))
        return result

    def test_deleted_storage_vms_offer_full_recovery_only_when_every_host_confirms_absence(self):
        for states in (('not deployed', 'running', 'running'), ('not deployed', 'not deployed', 'unknown'),
                       ('shut off', 'shut off', 'shut off')):
            with self.subTest(states=states):
                result = self.center_status(states)
                self.assertEqual(result['raw']['scvm_bootstrap_status'], 'true')
                self.assertNotIn('recover_storage_vm', result['available_actions'])
                self.assertNotIn('configure_storage_vm', result['available_actions'])
        result = self.center_status(('not deployed',) * 3)
        self.assertEqual(result['message_key'], 'storage_vm_recovery_required')
        self.assertIn('recover_storage_vm', result['available_actions'])
        self.assertNotIn('open_storage_center', result['available_actions'])

    def test_existing_glue_restore_and_new_glue_configuration_have_distinct_actions(self):
        running = ('running',) * 3
        result = self.center_status(running, glue={'cluster_status': 'HEALTH_OK'})
        self.assertIn('open_storage_center', result['available_actions'])
        self.assertNotIn('configure_storage_vm', result['available_actions'])
        # Even a legacy installation with no saved FSID can positively identify newly installed guests.
        result = self.center_status(running, guests_fresh=True, glue={'cluster_status': 'HEALTH_ERR', 'json_raw': 'N/A'})
        self.assertIn('configure_storage_vm', result['available_actions'])
        self.assertNotIn('open_storage_center', result['available_actions'])
        saved = {'bootstrap': {'scvm': 'false'}, 'deployment_identity': {'scvm_redeploy': True}}
        result = self.center_status(running, flags=saved)
        self.assertEqual(result['message_key'], 'storage_vms_initializing')
        result = self.center_status(running, flags=saved, guests_fresh=True)
        self.assertIn('configure_storage_vm', result['available_actions'])

    def test_changed_glue_fsid_is_reported_without_offering_bootstrap_of_an_existing_cluster(self):
        settings = {'bootstrap': {'scvm': 'true'}, 'deployment_identity': {'scvm': 'previous'}}
        result = self.center_status(('running',) * 3, flags=settings,
                                    glue={'cluster_status': 'HEALTH_OK', 'json_raw': {'fsid': 'replacement'}})
        self.assertEqual(result['message_key'], 'storage_identity_changed')
        self.assertNotIn('open_storage_center', result['available_actions'])
        self.assertNotIn('configure_storage_vm', result['available_actions'])

    def test_missing_or_fresh_ccvm_invalidates_only_cloud_and_wall_display(self):
        for state, evidence in (('not deployed', {}), ('running', {'fresh': True, 'identity': 'new'})):
            with self.subTest(state=state, evidence=evidence):
                result = self.center_status(('running',) * 3, ccvm=state, cloud=evidence)
                self.assertEqual(result['raw']['scvm_bootstrap_status'], 'true')
                self.assertEqual(result['raw']['ccvm_bootstrap_status'], 'false')
                self.assertEqual(result['raw']['wall_monitoring_status'], 'false')
                self.assertNotIn('open_monitoring_center', result['available_actions'])
                action = 'deploy_cloud_vm' if state == 'not deployed' else 'configure_cloud_vm'
                self.assertIn(action, result['available_actions'])
        for state in ('shut off', 'unknown'):
            result = self.center_status(('running',) * 3, ccvm=state)
            self.assertEqual(result['raw']['ccvm_bootstrap_status'], 'true')
            self.assertEqual(result['raw']['wall_monitoring_status'], 'true')
            self.assertNotIn('deploy_cloud_vm', result['available_actions'])


if __name__ == '__main__':
    unittest.main()
