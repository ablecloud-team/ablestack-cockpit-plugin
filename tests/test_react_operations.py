"""Contract and task tests. Commands, VM operations and credentials are fixture-only."""
import importlib.util
import json
import os
import signal
from pathlib import Path
import subprocess
import io
from contextlib import redirect_stdout
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python/react_bridge'))
sys.path.insert(0, str(ROOT / 'python/vm'))
import operations
import guest_ssh
import tasks
import workflows
import mold
import progress


def adapter():
    a = Mock()
    a.ROOT = ROOT
    a.cluster.return_value = {'type': 'ablestack-hci', 'hosts': [
        {'hostname': 'cube1', 'index': '1', 'ablecube': '10.0.0.1', 'scvmMngt': '10.0.0.11',
         'scvm': '100.100.0.11', 'scvmCn': '100.200.0.11'}], 'ccvm': {'ip': '10.0.0.10'}}
    a.tool.return_value = {'code': 200, 'val': 'done'}
    a.success.side_effect = lambda value: value
    a.props.return_value = {}
    return a


def request(path, body=None, method='POST'):
    return {'path': '/api/v1/cube/' + path, 'body': body or {}, 'method': method}


class OperationTests(unittest.TestCase):
    def test_existing_wall_shortcut_uses_the_mold_hostname_and_wall_port(self):
        a = adapter()
        for url, expected in (
            ('https://192.0.2.10:18443/client', 'https://192.0.2.10:18081'),
            ('https://[2001:db8::10]:18443/client', 'https://[2001:db8::10]:18081'),
        ):
            with self.subTest(url=url):
                a.props.return_value = {'cloud_center': {'mode': 'external', 'url': url}}
                result = operations.dispatch(a, request('url?option=wallCenter', method='GET'))
                self.assertEqual(result['val']['wallCenter'], expected)
        a.tool.assert_not_called()

    def test_wall_shortcut_uses_the_saved_dashboard_and_selection_in_external_mode(self):
        a = adapter()
        mold_url = 'https://mold.example.test:18443/client'
        path = '/d/site-monitoring/overview?var-cluster=remote-glue'
        a.props.return_value = {'cloud_center': {'mode': 'external', 'url': mold_url, 'wall_dashboard_path': path}}
        self.assertEqual(operations.dispatch(a, request('url?option=wallCenter', method='GET'))['val']['wallCenter'],
                         'https://mold.example.test:18081' + path)
        self.assertEqual(operations.dispatch(a, request('url?option=cloudCenter', method='GET'))['val']['cloudCenter'],
                         mold_url)
        a.props.return_value['cloud_center']['mode'] = 'local'
        operations.dispatch(a, request('url?option=wallCenter', method='GET'))
        self.assertEqual(a.tool.call_args.args[:2], ('url/create_address.py', ['wallCenter']))

    def test_invalid_wall_path_uses_the_default_shortcut_and_cannot_be_saved(self):
        a = adapter()
        url = 'https://mold.example.test'
        for bad in ('https://other.example.test/', '//other.example.test/', '/\\other.example.test', '/d/#anchor'):
            with self.subTest(path=bad):
                a.props.return_value = {'cloud_center': {'mode': 'external', 'url': url, 'wall_dashboard_path': bad}}
                result = operations.dispatch(a, request('url?option=wallCenter', method='GET'))
                self.assertEqual(result['val']['wallCenter'], url + ':18081')
                with self.assertRaisesRegex(ValueError, 'Wall 대시보드'):
                    operations.dispatch(a, request('cloud-center/config', {
                        'action': 'set-external', 'url': url, 'wall_dashboard_path': bad}))

    def test_external_center_keeps_the_dashboard_path_when_editing_the_same_mold(self):
        a = adapter()
        url = 'https://mold.example.test:18443'
        path = '/d/site-monitoring/overview?var-cluster=remote-glue'
        body = {'action': 'set-external', 'url': url, 'wall_dashboard_path': path}
        configuration = operations.dispatch(a, request('cloud-center/config', body))['val']
        self.assertEqual(configuration['wall_dashboard_path'], path)
        a.props.return_value = {'cloud_center': dict(configuration, registered=True)}
        confirm = {'action': 'confirm-registration', 'url': url, 'confirmed': True}
        self.assertEqual(operations.dispatch(a, request('cloud-center/config', confirm))['val']['wall_dashboard_path'], path)
        edit = {'action': 'set-external', 'url': url, 'name': '운영 클러스터'}
        self.assertEqual(operations.dispatch(a, request('cloud-center/config', edit))['val']['wall_dashboard_path'], path)
        edit['url'] = 'https://new-mold.example.test'
        self.assertNotIn('wall_dashboard_path', operations.dispatch(a, request('cloud-center/config', edit))['val'])

    def test_external_center_config_is_synced_and_registration_requires_explicit_confirmation(self):
        a = adapter()
        a.cluster.return_value['hosts'].extend([{'hostname': 'cube2'}, {'hostname': 'cube3'}])
        url = 'https://mold.example.test:18443/client'
        with patch.object(workflows.socket, 'gethostname', return_value='cube1.example'):
            response = operations.dispatch(a, request('cloud-center/config', {'action': 'set-external', 'url': url,
                                                                              'name': '운영 클러스터'}))
            config = {'mode': 'external', 'url': url, 'name': '운영 클러스터', 'registered': False}
            self.assertEqual(response['val'], config)
            self.assertEqual([call.kwargs['target'] for call in a.tool.call_args_list], ['cube2', 'cube3', 'cube1'])
            self.assertTrue(all(call.args[0] == 'common/center_progress.py' and json.loads(call.args[1][1]) == config
                                for call in a.tool.call_args_list))
            a.tool.reset_mock()
            a.props.return_value = {'cloud_center': config}
            for body in ({'confirmed': False, 'url': url}, {'confirmed': True, 'url': 'https://old-mold.example.test'}):
                with self.assertRaises(ValueError):
                    operations.dispatch(a, request('cloud-center/config', {'action': 'confirm-registration', **body}))
            a.tool.assert_not_called()
            registered = operations.dispatch(a, request('cloud-center/config', {'action': 'confirm-registration',
                                                                                 'confirmed': True, 'url': url}))
            self.assertTrue(registered['val']['registered'])

    def test_invalid_external_urls_and_local_ccvm_commands_are_rejected(self):
        a = adapter()
        for url in ('javascript:alert(1)', 'http://mold.example.test', 'https://user:pw@mold.example.test',
                    'https://mold.example.test\\@other.example.test', 'https://mold.example.test:bad'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'HTTPS'):
                operations.dispatch(a, request('cloud-center/config', {'action': 'set-external', 'url': url}))
        a.props.return_value = {'cloud_center': {'mode': 'external', 'url': 'https://mold.example.test'}}
        for endpoint in ('ccvm/lifecycle', 'ccvm/bootstrap', 'cloudinit/ccvm/generate', 'pcs/control', 'backup/manage'):
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, '기존 클라우드센터'):
                operations.dispatch(a, request(endpoint, {'action': 'initialize'}))
        with self.assertRaisesRegex(ValueError, '기존 클라우드센터'):
            workflows.deploy(a, {'only': ['cluster_apply', 'ccvm_prepare']}, Mock())
        a.tool.assert_not_called()

    def test_vm_can_switch_to_existing_mold_while_local_gfs_command_stays_available(self):
        a = adapter()
        a.cluster.return_value['type'] = 'ablestack-vm'
        response = operations.dispatch(a, request('cloud-center/config', {
            'action': 'set-external', 'url': 'https://mold.example:18443'}))
        a.props.return_value['cloud_center'] = response['val']
        with self.assertRaisesRegex(ValueError, '기존 클라우드센터'):
            operations.dispatch(a, request('gfs/manage', {'action': 'create-ccvm-cluster'}))
        with patch('gfs_cluster.prepare', return_value={'code': 200}) as prepare:
            self.assertEqual(operations.dispatch(a, request('gfs/manage', {'action': 'init-pcs-cluster'}))['code'], 200)
        prepare.assert_called_once()
        confirm = request('cloud-center/config', {'action': 'confirm-registration',
                                                 'url': response['val']['url'], 'confirmed': True})
        with self.assertRaisesRegex(ValueError, 'GFS2 공유 스토리지'):
            operations.dispatch(a, confirm)
        a.props.return_value['bootstrap'] = {'gfs_configure': 'true'}
        self.assertTrue(operations.dispatch(a, confirm)['val']['registered'])

    def test_gfs_creation_forwards_all_selected_disks_and_retires_settings_actions(self):
        a = adapter()
        operations.dispatch(a, request('gfs/manage', {'action': 'create-gfs',
                            'disks': ['/dev/sdb', '/dev/sdc']}))
        args = a.tool.call_args.args[1]
        self.assertEqual(args[args.index('--disks') + 1], '/dev/sdb,/dev/sdc')
        self.assertNotIn('--stripe-size-kib', args)
        a.tool.reset_mock()
        for action in ('get-gfs-settings', 'set-gfs-settings', 'check-gfs-capacity'):
            with self.subTest(action=action), self.assertRaises(ValueError):
                operations.dispatch(a, request('gfs/manage', {'action': action}))
        a.tool.assert_not_called()

    def test_nic_and_disk_inventory_reuse_current_collectors(self):
        a = adapter()
        operations.dispatch(a, request('nics?action=detail', method='GET'))
        operations.dispatch(a, request('disk?action=list', method='GET'))
        operations.dispatch(a, request('disk?action=gfs', method='GET'))
        self.assertEqual([call.args for call in a.tool.call_args_list],
                         [('nic/network_action.py', ['list']), ('disk/disk_action.py', ['list']), ('disk/disk_action.py', ['gfs-list'])])

    def test_get_cannot_execute_a_vm_mutation(self):
        a = adapter()
        with self.assertRaises(ValueError):
            operations.dispatch(a, request('scvm/lifecycle', {'action': 'delete'}, 'GET'))
        a.tool.assert_not_called()

    def test_scvm_reconfigure_plan_is_read_only_and_does_not_start_bootstrap(self):
        a = adapter()
        plan = {'fsid': '12345678-abcd-4321-9876-0123456789ab', 'targets': ['cube1', 'scvm1']}
        req = request('scvm/reconfigure-plan', method='GET')
        self.assertFalse(operations.should_queue(req))
        with patch.object(workflows, 'scvm_reconfigure_status', return_value=plan) as inspect, \
                patch.object(workflows, 'bootstrap') as bootstrap:
            self.assertEqual(operations.dispatch(a, req), plan)
        inspect.assert_called_once_with(a)
        bootstrap.assert_not_called()

    def test_vm_resources_keep_the_existing_cli_contract(self):
        a = adapter()
        a.tool.return_value = {'code': 200, 'val': {'numa_nodes': '2', 'numa_cpus': '8-15',
                                                 'hugepage_size_kib': 2048, 'hugepages_required': 16384}}
        with patch.object(progress, 'emit') as emit:
            operations.dispatch(a, request('scvm/lifecycle', {'action': 'resource', 'cpu': 8, 'memory': 32}))
        self.assertEqual(a.tool.call_args.args[:2], ('scvm_status/scvm_status_update.py', ['resource', '--cpu', '8', '--memory', '32']))
        emit.assert_any_call(a, 'SCVM NUMA 노드 2, CPU 8-15에 배치했습니다.')
        emit.assert_any_call(a, 'SCVM 메모리에 필요한 2048KiB HugePage 16384개를 확보했습니다.')

    def test_migration_uses_target_option_instead_of_nonexistent_node_option(self):
        a = adapter()
        a.pcs_target.return_value = 'cube1'
        operations.dispatch(a, request('pcs/control', {'action': 'move', 'target': 'cube2'}))
        self.assertEqual(a.tool.call_args.args[1], ['move', '--resource', 'cloudcenter_res', '--target', 'cube2'])

    def test_fencing_payload_matches_current_semicolon_cli(self):
        a = adapter()
        operations.dispatch(a, request('gfs/manage', {'action': 'configure-stonith',
            'stonith': [{'ipaddr': '10.1.0.1', 'login': 'admin', 'passwd': 'fixture', 'ipport': '623'}]}))
        args = a.tool.call_args.args[1]
        self.assertEqual(args, ['--configure-stonith', '10.1.0.1,623,admin,fixture', '--list-ip', 'cube1'])

    def test_gfs_delete_translates_singular_vg_and_lv_fields(self):
        a = adapter()
        operations.dispatch(a, request('gfs/manage', {'action': 'delete-gfs', 'vg_name': 'vg_glue', 'lv_name': 'lv_glue', 'disks': ['/dev/sdb']}))
        args = a.tool.call_args.args[1]
        self.assertIn('--vg-names', args)
        self.assertIn('--lv-names', args)
        self.assertNotIn('--vg-name', args)

    def test_version_update_accepts_existing_mold_mode(self):
        a = adapter()
        operations.dispatch(a, request('version/update', {'action': 'info', 'mount_path': '/mnt/iso', 'update_type': 'mold'}))
        self.assertEqual(a.tool.call_args.args[1], ['info', '--mount-path', '/mnt/iso', '--update-type', 'mold'])

    def test_version_update_log_is_read_only_and_does_not_queue_a_job(self):
        a = adapter()
        req = request('version/update', {'action': 'log', 'update_type': 'all'})
        self.assertFalse(operations.should_queue(req))
        operations.dispatch(a, req)
        self.assertEqual(a.tool.call_args.args[1], ['log', '--mount-path', '/', '--update-type', 'all'])

    def test_version_update_accepts_tools_kernel_check_and_install(self):
        for action in ('info', 'run'):
            with self.subTest(action=action):
                a = adapter()
                operations.dispatch(a, request('version/update', {'action': action, 'mount_path': '/mnt/iso', 'update_type': 'tools'}))
                self.assertEqual(a.tool.call_args.args[1], [action, '--mount-path', '/mnt/iso', '--update-type', 'tools'])

    def test_backup_and_restore_call_the_existing_backup_implementation(self):
        a = adapter()
        operations.dispatch(a, request('backup/manage', {'action': 'restore', 'target_file': '/mnt/backup/file.qcow2'}))
        self.assertEqual(a.tool.call_args.args[:2], ('backup/ccvm_backup.py', ['restore', '--target-file', '/mnt/backup/file.qcow2']))

    def test_ipmi_check_uses_the_existing_delimited_cli(self):
        a = adapter()
        operations.dispatch(a, request('gfs/manage', {'action': 'check-ipmi',
            'stonith': [{'ipaddr': '10.1.0.1', 'login': 'admin', 'passwd': 'fixture'}]}))
        self.assertIn('10.1.0.1,623,admin,fixture', a.tool.call_args.args[1])

    def test_fencing_is_restored_when_security_update_fails(self):
        a = adapter()
        def run(name, args, **_):
            if name.startswith('security_patch/'):
                raise RuntimeError('패치 실패')
            return {'code': 200}
        a.tool.side_effect = run
        with self.assertRaisesRegex(RuntimeError, '패치 실패'):
            operations.dispatch(a, request('security/patch', {'new_port': 2222}))
        self.assertEqual(a.tool.call_args.args[:2], ('gfs/gfs_manage.py', ['--check-stonith', '--control', 'security-enable']))

    def test_get_cannot_replace_ssh_keys(self):
        a = adapter()
        with self.assertRaises(ValueError):
            operations.dispatch(a, request('ssh/key', {'action': 'generate'}, 'GET'))
        a.command.assert_not_called()

    def test_generating_ssh_keys_registers_the_public_key_and_repairs_existing_hosts(self):
        a = adapter()
        a.command.side_effect = lambda argv: subprocess.run(
            argv, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / '.ssh'
            with patch.object(operations, 'SSH_KEY_DIR', root):
                operations.dispatch(a, request('ssh/key', {'action': 'generate'}))
                key = ' '.join((root / 'id_rsa.pub').read_text().split()[:2])
                authorized = root / 'authorized_keys'
                self.assertEqual(authorized.read_text(), key + '\n')

                private = (root / 'id_rsa').read_bytes()
                old_entry = 'ssh-ed25519 fixture-key existing administrator'
                authorized.write_text(old_entry)
                for _ in range(2):
                    operations.dispatch(a, request('ssh/key', {'action': 'generate'}))
                self.assertEqual((root / 'id_rsa').read_bytes(), private)
                self.assertEqual(authorized.read_text().splitlines(), [old_entry, key])
                self.assertEqual(authorized.stat().st_mode & 0o777, 0o600)

                restricted = 'from="192.0.2.1" ' + key + ' administrator policy\n'
                authorized.write_text(restricted)
                operations.dispatch(a, request('ssh/key', {'action': 'generate'}))
                self.assertEqual(authorized.read_text(), restricted)

    def test_importing_a_shared_ssh_bundle_only_authorizes_the_validated_key(self):
        try:
            import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
        except ImportError:
            self.skipTest('cryptography is required for the SSH bundle format')

        a = adapter()
        a.command.side_effect = lambda argv: subprocess.run(
            argv, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / 'first'
            peer = Path(directory) / 'peer'
            with patch.object(operations, 'SSH_KEY_DIR', first):
                operations.dispatch(a, request('ssh/key', {'action': 'generate'}))
                bundle = operations.dispatch(a, request('ssh/key', {'action': 'download'}))
                public = first / 'id_rsa.pub'
                public.write_text(public.read_text() + 'ssh-ed25519 unexpected-key\n')
                invalid_bundle = operations.dispatch(a, request('ssh/key', {'action': 'download'}))

            with patch.object(operations, 'SSH_KEY_DIR', peer):
                for _ in range(2):
                    operations.dispatch(a, request('ssh/key', {'action': 'upload', 'content': bundle['content']}))
                self.assertEqual((peer / 'id_rsa').read_bytes(), (first / 'id_rsa').read_bytes())
                self.assertEqual((peer / 'authorized_keys').read_text(), (first / 'authorized_keys').read_text())
                with self.assertRaisesRegex(ValueError, 'SSH KEY 내용'):
                    operations.dispatch(a, request('ssh/key', {'action': 'upload', 'content': invalid_bundle['content']}))
                self.assertEqual((peer / 'authorized_keys').read_text(), (first / 'authorized_keys').read_text())

    def test_shared_storage_redeployment_preserves_gfs(self):
        a = adapter()
        a.cluster.return_value['type'] = 'ablestack-vm'
        a.command.return_value = ''
        workflows.ccvm_lifecycle(a, 'initialize')
        called = [call.args[0] for call in a.tool.call_args_list]
        self.assertNotIn('vm/reset_cloud_center.py', called)
        self.assertNotIn('gfs/gfs_manage.py', called)

    def test_ccvm_initialization_resets_only_its_center_state_on_every_supported_product(self):
        for kind in ('ablestack-hci', 'ablestack-hci-filesystem', 'ablestack-vm', 'ablestack-standalone'):
            with self.subTest(kind=kind):
                a = adapter()
                a.cluster.return_value['type'] = kind
                a.cluster.return_value['hosts'].append({'hostname': 'cube2'})
                a.vm_state.return_value = 'not deployed'
                a.pcs_status.return_value = {'code': 400 if kind == 'ablestack-hci' else 200}
                a.command.return_value = ''
                workflows.ccvm_lifecycle(a, 'initialize')
                updates = [entry for entry in a.tool.call_args_list if entry.args[0] == 'common/center_progress.py']
                self.assertEqual([entry.args[1] for entry in updates],
                                 [['ccvm-redeploy']] * (1 if kind == 'ablestack-standalone' else 2))
                self.assertEqual([entry.kwargs['target'] for entry in updates],
                                 [None] if kind == 'ablestack-standalone' else ['cube1', 'cube2'])
                self.assertEqual(a.tool.call_args_list[0], updates[0])

    def test_unreachable_ccvm_host_blocks_initialization_and_flag_updates(self):
        a = adapter()
        a.vm_state.side_effect = RuntimeError('query failed')
        with self.assertRaisesRegex(RuntimeError, 'cube1'):
            workflows.ccvm_lifecycle(a, 'initialize')
        a.tool.assert_not_called()

    def test_existing_gfs_cluster_without_ccvm_resource_creates_the_right_resource(self):
        a = adapter()
        a.cluster.return_value['type'] = 'ablestack-vm'
        a.pcs_status.return_value = {'code': 200, 'val': {'resource_started': False}}
        a.command.return_value = '<crm_mon><resources><clone id="glue-gfs-clone"/></resources></crm_mon>'
        workflows.ccvm_lifecycle(a, 'start')
        args = a.tool.call_args.args[1]
        self.assertIn('--create-ccvm-cluster', args)
        self.assertEqual(args[args.index('--cluster-name') + 1], 'cloudcenter_res')

    def test_hci_filesystem_ccvm_uses_its_existing_disk_preparation_workflow(self):
        a = adapter()
        a.cluster.return_value['type'] = 'ablestack-hci-filesystem'
        workflows.ccvm_lifecycle(a, 'setup')
        self.assertEqual(a.tool.call_args.args[0], 'vm/setup_pcs_cluster.py')

    def test_ccvm_license_registration_uses_current_host_script_on_the_guest(self):
        a = adapter()
        a.parse_output.side_effect = json.loads
        a.command.return_value = '{"code":"200"}'
        with tempfile.TemporaryDirectory() as directory:
            license_file = Path(directory) / 'license'
            license_file.write_bytes(b'fixture')
            a.tool.return_value = {'code': '200', 'val': {'status': 'active', 'file_path': str(license_file)}}
            with patch.object(workflows, 'wait_ready') as wait, patch.object(workflows, 'sync_known_hosts') as sync:
                self.assertEqual(workflows.apply_license(a, ['ccvm']), {'code': 200})
        wait.assert_called_once_with(a, 'ccvm-mngt')
        sync.assert_called_once_with(a, required=('ccvm',))
        a.tool.assert_called_once_with('license/register_license.py', ['--status'], target=None, timeout=3600)
        a.command.assert_called_once_with(
            ['python3', '-', '--license-content', 'Zml4dHVyZQ==', '--original-filename', 'license'],
            target='ccvm-mngt', timeout=3600, stdin=(ROOT / 'python/license/register_license.py').read_bytes())

    def test_scvm_deployment_waits_for_the_guest_before_registering_ssh_keys(self):
        a = adapter()
        reporter = Mock()
        reporter.step.side_effect = lambda _name, _label, action: action()
        with patch.multiple(workflows, scvm_prepare=Mock(return_value={'code': 200}),
                            wait_ready=Mock(), sync_known_hosts=Mock()):
            order = Mock()
            for name in ('scvm_prepare', 'wait_ready', 'sync_known_hosts'):
                order.attach_mock(getattr(workflows, name), name)
            workflows.deploy(a, {'only': ['scvm_prepare'], 'scvm_by_host': {'cube1': {}}}, reporter)
        self.assertEqual([entry[0] for entry in order.mock_calls], ['scvm_prepare', 'wait_ready', 'sync_known_hosts'])
        self.assertEqual(order.mock_calls[1].args, (a, 'scvm1'))
        self.assertEqual(order.mock_calls[2].kwargs, {'required': ('scvm1',)})

    def test_vm_ssh_host_key_rotation_preserves_unrelated_entries_and_contextual_aliases(self):
        from base64 import b64encode

        kind = 'ssh-ed25519'
        def identity(port, tag):
            key = b64encode(len(kind).to_bytes(4, 'big') + kind.encode() + tag).decode()
            return {'ports': [port], 'keys': [(kind, key)]}

        addresses = {'scvm1': ['192.0.2.11', '198.51.100.11'], 'scvm2': ['192.0.2.12']}
        prior = 'unrelated.example ' + kind + ' independent-key\n'
        hosts = '192.0.2.11 scvm1-mngt\n198.51.100.11 scvm scvm1\n192.0.2.12 scvm2\n'
        first = identity(22, b'first')
        second = identity(2222, b'second')
        registered = guest_ssh.merge_known_hosts(prior, hosts, addresses, {'scvm1': first, 'scvm2': second})
        self.assertIn(',scvm,scvm1,scvm1-mngt ', registered)
        self.assertIn('[scvm2]:2222 ', registered)
        self.assertEqual(guest_ssh.merge_known_hosts(registered, hosts, addresses, {}), registered)

        rotated = identity(2222, b'rotated')
        new_hosts = hosts.replace('scvm scvm1', 'scvm1').replace('scvm2\n', 'scvm scvm2\n')
        result = guest_ssh.merge_known_hosts(registered, new_hosts, addresses, {'scvm2': rotated})
        self.assertTrue(result.startswith(prior))
        self.assertIn(first['keys'][0][1], result)
        self.assertNotIn(',scvm,', result)
        new_entry = next(line for line in result.splitlines() if line.endswith('ablestack-vm:scvm2'))
        self.assertIn('[scvm]:2222', new_entry.split()[0].split(','))
        self.assertNotIn(second['keys'][0][1], result)
        self.assertIn(rotated['keys'][0][1], result)

    def test_internal_time_servers_never_point_to_the_current_host(self):
        result = workflows.chrony_settings('server old.pool iburst\nrtcsync\n', ['10.0.0.1', '10.0.0.2', '10.0.0.2'], ['10.0.0.1'], 'master')
        self.assertNotIn('server 10.0.0.1', result)
        self.assertEqual(result.count('server 10.0.0.2'), 1)
        self.assertIn('local stratum 10', result)
        self.assertIn('rtcsync', result)

    def test_shared_image_inventory_preserves_the_stable_device_path(self):
        a = adapter()
        a.tool.return_value = {'code': 200, 'val': {'blockdevices': [{'name': 'rbd0', 'path': '/dev/rbd0', 'rbd_path': '/dev/rbd/rbd/gfs01'}]}}
        reporter = Mock()
        reporter.step.side_effect = lambda _name, _message, function: function()
        with patch.object(workflows, 'storage_action', return_value={'code': 200}) as storage:
            workflows.deploy(a, {'only': ['storage_prepare'], 'gfs': {}}, reporter)
        initialize = storage.call_args_list[0].args[2]
        self.assertEqual(initialize['disks'], ['/dev/rbd/rbd/gfs01'])
        self.assertEqual(initialize['vg_name'], 'vg_glue')
        self.assertEqual(storage.call_args_list[-1].args[2]['action'], 'set-alert')

    def test_host_removal_stops_before_mutation_if_a_vm_is_running(self):
        a = adapter()
        a.command.return_value = 'scvm\n'
        reporter = Mock()
        reporter.step.side_effect = lambda _name, _message, function: function()
        with self.assertRaisesRegex(ValueError, '가상머신'):
            workflows.remove_host(a, 'cube1', reporter)
        a.tool.assert_not_called()

    def test_names_and_device_arguments_cannot_contain_shell_commands(self):
        for value in ('cube1; reboot', '$(id)', '/dev/sdb\nreboot', '--help', ''):
            with self.subTest(value=value), self.assertRaises(ValueError):
                operations.atom(value)

    def test_all_in_one_rejects_unknown_or_repeated_steps(self):
        a = adapter()
        for steps in (['unknown'], ['scvm_prepare', 'scvm_prepare'], []):
            with self.assertRaises(ValueError):
                workflows.deploy(a, {'only': steps}, Mock())
        a.tool.assert_not_called()

    def test_final_verification_does_not_mark_an_incomplete_cluster_as_completed(self):
        a = adapter()
        a.deployment_status.return_value = {'code': 200, 'data': {'stage': 'cloud_center_configure'}}
        reporter = Mock()
        reporter.step.side_effect = lambda _name, _message, function: function()
        with self.assertRaisesRegex(ValueError, '완료되지 않았습니다'):
            workflows.deploy(a, {'only': ['system_profile']}, reporter)

    def test_fresh_scvm_deploy_targets_only_the_missing_local_vm_without_data_disks(self):
        a = adapter()
        a.vm_state.return_value = 'not deployed'
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'none',
                      'disk_passthrough_list': ['/dev/disk/by-id/previous-disk'],
                      'management_network_bridge': 'bridge0', 'storage_traffic_network_type': 'bridge',
                      'server_network_bridge': 'storage0', 'replication_network_bridge': 'replica0'}
        with patch.object(workflows.socket, 'gethostname', return_value='cube1.example'), \
             patch.object(workflows, 'cloudinit') as cloudinit:
            phases = Mock()
            workflows.scvm_prepare(a, {'cube1': definition}, {'cube1': {'hostname': 'scvm2'}}, missing_only=True,
                                   report_phase=phases)
            self.assertEqual([call.args[0] for call in phases.call_args_list], ['initialize', 'cloudinit', 'configure', 'deploy'])
            cloudinit.assert_called_once_with(a, 'scvm', {}, 'cube1')
            a.vm_state.assert_called_once_with('scvm')
            xml, setup = a.tool.call_args_list
            self.assertEqual(xml.args[0], 'vm/create_scvm_xml.py')
            self.assertIn('none', xml.args[1])
            self.assertNotIn('--disk-passthrough-list', xml.args[1])
            self.assertEqual(setup.args, ('vm/setup_storage_vm.py', ['--missing-only']))
            self.assertIsNone(setup.kwargs['target'])

            a.tool.reset_mock()
            with self.assertRaisesRegex(ValueError, '현재 호스트'):
                workflows.scvm_prepare(a, {'cube2': definition}, missing_only=True)
            a.vm_state.return_value = 'shut off'
            with self.assertRaisesRegex(ValueError, '이미 등록'):
                workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
            a.tool.assert_not_called()

    def test_fresh_scvm_deploy_passes_selected_storage_to_xml_without_reset(self):
        for mode, device in (('raid_passthrough', '0000:43:00.0'),
                             ('disk_passthrough', '/dev/disk/by-id/fixture'),
                             ('lun_passthrough', '/dev/disk/by-id/lun-fixture')):
            with self.subTest(mode=mode):
                a = adapter()
                a.vm_state.return_value = 'not deployed'
                definition = {'cpu': 8, 'memory': 16, 'disk_type': mode, f'{mode}_list': [device],
                              'management_network_bridge': 'bridge0', 'storage_traffic_network_type': 'bridge'}
                with patch.object(workflows.socket, 'gethostname', return_value='cube1'), \
                     patch.object(workflows, 'cloudinit'):
                    workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
                    xml_call, setup_call = a.tool.call_args_list
                    self.assertEqual(xml_call.args[0], 'vm/create_scvm_xml.py')
                    args = xml_call.args[1]
                    self.assertIn('--fresh', args)
                    self.assertEqual(args[args.index('--disk-type') + 1], mode)
                    self.assertEqual(args[args.index(f'--{mode.replace("_", "-")}-list') + 1], device)
                    self.assertEqual(setup_call.args, ('vm/setup_storage_vm.py', ['--missing-only']))

                    a.tool.reset_mock()
                    definition[f'{mode}_list'] = []
                    with self.assertRaisesRegex(ValueError, '스토리지 장치'):
                        workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
                    a.tool.assert_not_called()

    def test_fresh_scvm_deploy_cannot_run_cluster_bootstrap(self):
        a = adapter()
        with self.assertRaisesRegex(ValueError, '새 스토리지센터 VM'):
            workflows.deploy(a, {'only': ['scvm_prepare', 'scvm_bootstrap'], 'scvm_missing_only': True}, Mock())
        a.tool.assert_not_called()

    def test_fresh_scvm_only_resets_completion_if_all_hosts_are_missing(self):
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'none', 'management_network_bridge': 'bridge0',
                      'storage_traffic_network_type': 'bridge'}
        for other_state in ('not deployed', 'running', 'shut off', 'unknown'):
            with self.subTest(other_state=other_state):
                a = adapter()
                a.props.return_value = {'bootstrap': {'scvm': 'true'}}
                a.cluster.return_value['hosts'].append({'hostname': 'cube2'})
                a.vm_state.return_value = 'not deployed'
                with patch.object(workflows.socket, 'gethostname', return_value='cube1'), \
                     patch.object(workflows, 'vm_inventory', return_value={'cube1': 'not deployed', 'cube2': other_state}), \
                     patch.object(workflows, 'cloudinit'):
                    if other_state == 'unknown':
                        with self.assertRaisesRegex(RuntimeError, 'cube2'):
                            workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
                        a.tool.assert_not_called()
                        continue
                    workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
                calls = a.tool.call_args_list
                if other_state == 'not deployed':
                    self.assertEqual([call.args[1] for call in calls[:2]], [['scvm-redeploy'], ['scvm-redeploy']])
                    self.assertEqual([call.kwargs['target'] for call in calls[:2]], ['cube1', 'cube2'])
                else:
                    self.assertFalse(any(call.args[0] == 'common/center_progress.py' for call in calls))
                self.assertFalse(any(call.args[0] == 'vm/reset_storage_center.py' for call in calls))

    def test_scvm_restore_and_stop_leave_the_cluster_completion_file_alone(self):
        for action in ('restore', 'stop', 'delete'):
            a = adapter()
            operations.dispatch(a, request('scvm/lifecycle', {'action': action}))
            a.tool.assert_called_once_with('scvm_status/scvm_status_update.py', [action], target=None, timeout=3600)

    def test_old_scvm_restore_is_unavailable_once_full_redeployment_begins(self):
        a = adapter()
        a.props.return_value = {'deployment_identity': {'scvm_redeploy': True}}
        with self.assertRaisesRegex(ValueError, '새 VM을 배포'):
            operations.dispatch(a, request('scvm/lifecycle', {'action': 'restore'}))
        a.tool.assert_not_called()

    def test_scvm_redeployment_does_not_touch_vm_files_if_flag_sync_fails(self):
        a = adapter()
        a.props.return_value = {'bootstrap': {'scvm': 'true'}}
        a.cluster.return_value['hosts'].extend([{'hostname': 'cube2'}, {'hostname': 'cube3'}])
        a.vm_state.return_value = 'not deployed'
        a.tool.side_effect = [{'code': 200}, RuntimeError('agent unavailable'), {'code': 200}]
        states = dict.fromkeys(('cube1', 'cube2', 'cube3'), 'not deployed')
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'none', 'management_network_bridge': 'bridge0',
                      'storage_traffic_network_type': 'bridge'}
        with patch.object(workflows.socket, 'gethostname', return_value='cube1'), \
             patch.object(workflows, 'vm_inventory', return_value=states):
            with self.assertRaisesRegex(RuntimeError, 'cube2'):
                workflows.scvm_prepare(a, {'cube1': definition}, missing_only=True)
        self.assertTrue(all(call.args[0] == 'common/center_progress.py' for call in a.tool.call_args_list))
        a.command.assert_not_called()

    def test_scvm_single_passthrough_uses_pci_bound_cloudinit_profiles_and_selected_pci_devices(self):
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'disk_passthrough',
                      'disk_passthrough_list': ['/dev/disk/by-id/fixture'], 'management_network_bridge': 'bridge0',
                      'storage_traffic_network_type': 'nic_passthrough',
                      'server_nic_passthrough': '0000:b1:00.0', 'replication_nic_passthrough': '0000:b1:00.1'}
        for missing_only in (False, True):
            with self.subTest(missing_only=missing_only):
                a = adapter()
                a.vm_state.return_value = 'not deployed'
                a.command.return_value = 'fixture /etc/hosts'
                with patch.object(workflows.socket, 'gethostname', return_value='cube1'), \
                     patch.object(Path, 'read_text', side_effect=('fixture private key', 'fixture public key')):
                    workflows.scvm_prepare(a, {'cube1': definition}, missing_only=missing_only)
                calls = {call.args[0]: call.args[1] for call in a.tool.call_args_list}
                self.assertIn('--storage-passthrough', calls['vm/create_scvm_cloudinit.py'])
                xml = calls['vm/create_scvm_xml.py']
                for role in ('server', 'replication'):
                    offset = xml.index(f'--{role}-nic-passthrough') + 1
                    self.assertEqual(xml[offset], definition[f'{role}_nic_passthrough'])

    def test_scvm_bonds_are_forwarded_to_cloudinit_and_all_four_pci_devices_go_to_libvirt(self):
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'disk_passthrough',
                      'disk_passthrough_list': ['/dev/disk/by-id/fixture'], 'management_network_bridge': 'bridge0',
                      'storage_traffic_network_type': 'nic_passthrough_bonding',
                      'server_nic_passthrough_bonding_list': ['0000:41:00.0', '0000:42:00.0'],
                      'replication_nic_passthrough_bonding_list': ['0000:41:00.1', '0000:42:00.1'],
                      'storage_bonds': {'pn': {'name': 'bond9', 'primary': '0000:42:00.0', 'mtu': 8900},
                                        'cn': {'mode': '802.3ad', 'lacp_rate': 'fast'}}}
        for missing_only in (False, True):
            with self.subTest(missing_only=missing_only):
                a = adapter()
                a.vm_state.return_value = 'not deployed'
                a.command.return_value = 'fixture /etc/hosts'
                with patch.object(workflows.socket, 'gethostname', return_value='cube1'), \
                     patch.object(Path, 'read_text', side_effect=('fixture private key', 'fixture public key')):
                    workflows.scvm_prepare(a, {'cube1': definition}, missing_only=missing_only)
                calls = {call.args[0]: call.args[1] for call in a.tool.call_args_list}
                seed = calls['vm/create_scvm_cloudinit.py']
                bonds = json.loads(seed[seed.index('--storage-bonds') + 1])
                self.assertEqual(bonds['pn']['name'], 'bond9')
                self.assertEqual(bonds['pn']['primary'], 'enp0s23')
                self.assertEqual(bonds['pn']['mtu'], 8900)
                self.assertEqual(bonds['cn']['lacp_rate'], 'fast')
                self.assertEqual(bonds['cn']['mtu'], 9000)
                xml = calls['vm/create_scvm_xml.py']
                for network in ('server', 'replication'):
                    offset = xml.index(f'--{network}-nic-passthrough-bonding-list') + 1
                    self.assertEqual(xml[offset:offset + 2], definition[f'{network}_nic_passthrough_bonding_list'])

        a = adapter()
        for value in (67, 65536, 9000.5, '9000', True):
            with self.subTest(mtu=value), self.assertRaisesRegex(ValueError, 'PN MTU'):
                invalid_bonds = dict(definition['storage_bonds'], pn={'mtu': value})
                workflows.scvm_prepare(a, {'cube1': dict(definition, storage_bonds=invalid_bonds)})
        definition['replication_nic_passthrough_bonding_list'][0] = '0000:41:00.0'
        with self.assertRaisesRegex(ValueError, '서로 다른 물리 NIC'):
            workflows.scvm_prepare(a, {'cube1': definition})
        a.tool.assert_not_called()

    def test_vm_disk_passthrough_still_uses_current_xml_generator(self):
        a = adapter()
        definition = {'cpu': 8, 'memory': 16, 'disk_type': 'disk_passthrough',
                      'disk_passthrough_list': ['/dev/disk/by-id/wwn-fixture'],
                      'management_network_bridge': 'bridge0', 'storage_traffic_network_type': 'bridge',
                      'server_network_bridge': 'storage0', 'replication_network_bridge': 'replica0'}
        a.tool.side_effect = [
            {'code': 200}, {'code': 200, 'val': {'numa_nodes': '2', 'numa_cpus': '8-15'}}, {'code': 200},
        ]
        with patch.object(workflows, 'cloudinit'), patch.object(progress, 'emit') as emit:
            workflows.scvm_prepare(a, {'cube1': definition})
        args = a.tool.call_args_list[1].args
        self.assertEqual(args[0], 'vm/create_scvm_xml.py')
        self.assertIn('disk_passthrough', args[1])
        self.assertIn('--disk-passthrough-list', args[1])
        emit.assert_any_call(a, 'cube1 · SCVM NUMA 노드 2, CPU 8-15에 배치했습니다.')

    def test_bootstrap_reuses_jumbo_gate_and_korean_progress_script(self):
        a = adapter()
        a.tool.return_value = {'code': 200, 'val': {'status': 'active', 'oem': None}}
        with patch.object(workflows, 'wait_ready') as ready:
            workflows.bootstrap(a, 'scvm')
        ready.assert_called_once_with(a, 'scvm-mngt')
        self.assertEqual(a.command.call_args.args[0][-3:], [str(ROOT / 'python/bootstrap/center_bootstrap.py'), 'scvm', 'ablestack'])

    def test_bootstrap_failure_returns_only_the_cause_and_log_location(self):
        a = adapter()
        a.tool.return_value = {'code': 200, 'val': {'status': 'active'}}
        a.command.side_effect = RuntimeError('\n'.join(
            '[ABLESTACK-PROGRESS] ' + line for line in (
                'Glue 초기화를 시작합니다.', '오류 원인: scvm1에 process.yml이 없습니다.',
                '오류: 모니터링 설정을 확인합니다. (종료 코드 1)', '구성 실패: 스크립트를 완료하지 못했습니다.',
            )
        ))
        with patch.object(workflows, 'wait_ready'), self.assertRaises(RuntimeError) as error:
            workflows.bootstrap(a, 'scvm')
        self.assertEqual(str(error.exception), 'scvm1에 process.yml이 없습니다.\n'
                         '자세한 내용은 /var/log/scvm_bootstrap.log에서 확인해 주세요.')

    def test_cloud_init_terminal_errors_do_not_retry_for_twenty_minutes(self):
        for status in ('error', 'degraded', 'disabled', 'done'):
            a = adapter()
            a.tool.return_value = {'code': 500, 'val': ['status: ' + status]}
            with self.subTest(status=status), patch.object(workflows.time, 'sleep') as sleep:
                with self.assertRaisesRegex(ValueError, 'cloud-init-output.log'):
                    workflows.wait_ready(a, 'scvm-mngt')
                sleep.assert_not_called()
                self.assertEqual(a.tool.call_count, 1)

    def test_cloud_init_running_is_retried_until_done_and_transient_failure_has_a_deadline(self):
        a = adapter()
        a.tool.side_effect = [{'code': 200, 'val': ['status: running']}, {'code': 200, 'val': ['status: done']}]
        with patch.object(workflows.time, 'sleep'):
            self.assertEqual(workflows.wait_ready(a, 'scvm-mngt'), {'code': 200})
        a.tool.side_effect = OSError('connection unavailable')
        with patch.object(workflows.time, 'monotonic', side_effect=range(100)), patch.object(workflows.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, '초과'):
                workflows.wait_ready(a, 'scvm-mngt', timeout=10)

    def test_ccvm_wait_reports_initial_setup_once_while_polling(self):
        a = adapter()
        a.tool.side_effect = [
            OSError('connection unavailable'),
            {'code': 200, 'val': ['status: running']},
            {'code': 200, 'val': ['status: done']},
        ]
        with patch.object(workflows.time, 'monotonic', side_effect=(0, 1, 2, 35, 68)), \
                patch.object(workflows.time, 'sleep') as sleep, patch.object(workflows, 'emit') as emit:
            self.assertEqual(workflows.wait_ready(a, 'ccvm-mngt'), {'code': 200})
        emit.assert_called_once_with(a, '클라우드센터 가상머신 초기 설정을 하는 중입니다.')
        self.assertEqual(sleep.call_count, 2)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = Path(self.temp.name) / 'execution.log'
        self.a = adapter()
        self.a.TASK_LOG = self.log

    def logs(self):
        return self.log.read_text() if self.log.exists() else ''

    def test_checked_operation_logs_progress_before_execution_without_private_arguments(self):
        secret = 'private-ipmi-password'
        def execute(*_args, **_options):
            self.assertIn('호스트 장애 격리 장치 구성 작업을 시작합니다.', self.logs())
            self.assertNotIn('작업이 완료되었습니다.', self.logs())
            return {'code': 200, 'val': 'private-command-output'}
        self.a.tool.side_effect = execute
        operations.dispatch(self.a, request('gfs/manage', {'action': 'configure-stonith',
            'stonith': [{'ipaddr': '10.1.0.1', 'login': 'admin', 'passwd': secret}]}))
        self.assertIn('호스트 장애 격리 장치 구성 작업이 완료되었습니다.', self.logs())
        for private in (secret, '10.1.0.1', 'private-command-output', '--configure-stonith'):
            self.assertNotIn(private, self.logs())
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)

    def test_cluster_preparation_reports_actual_phases_and_keeps_registration_private(self):
        chrony = Path(self.temp.name) / 'chrony.conf'
        chrony.write_text('pool previous.example iburst\n')
        payload = {'cluster': {'type': 'ablestack-hci', 'hosts': self.a.cluster()['hosts']},
                   'enrollment': {'source': 'existing', 'registration': {'private_key': 'private-enrollment-key'}},
                   'time_servers': ['time.example'], 'time_role': 'master'}
        with patch.object(workflows, 'Path', return_value=chrony):
            self.assertEqual(workflows.cluster_apply(self.a, payload)['code'], 200)
        labels = ['클러스터 종류와 호스트 구성 정보를 확인합니다.', '호스트 통신 등록 및 연결 설정 적용 작업을 시작합니다.',
                  '클러스터 프로파일 및 호스트 정보 적용 작업을 시작합니다.',
                  '시간 동기화 설정 적용 및 서비스 재시작 작업을 시작합니다.', '클러스터 구성 준비가 완료되었습니다.']
        positions = [self.logs().index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        self.assertGreaterEqual(len(self.logs().splitlines()), 9)
        self.assertIn('server time.example iburst', chrony.read_text())
        self.a.command.assert_called_with(['systemctl', 'restart', 'chronyd.service'])
        self.assertNotIn('private-enrollment-key', self.logs())

    def test_cluster_preparation_with_existing_mold_omits_local_ccvm_and_pcs(self):
        config = {'mode': 'external', 'url': 'https://mold.example:18443', 'name': '관리 HCI'}
        payload = {'cluster': {'type': 'ablestack-hci', 'hosts': self.a.cluster()['hosts'],
                               'cloud_center': config, 'ccvm': {'ip': '192.0.2.9'},
                               'pcs_cluster_list': ['192.0.2.1']}}
        workflows.cluster_apply(self.a, payload)
        enrollment = json.loads(self.a.command.call_args.kwargs['stdin'])['cluster']['clusterConfig']
        self.assertEqual(enrollment['ccvm'], {'ip': ''})
        self.assertEqual(enrollment['pcsCluster'], {})
        self.assertEqual(enrollment['cloud_center'], dict(config, registered=False))
        insert, save = self.a.tool.call_args_list
        self.assertIn('--existing-cloud-center', insert.args[1])
        self.assertNotIn('--ccvm-mngt-ip', insert.args[1])
        self.assertNotIn('--pcs-cluster-list', insert.args[1])
        self.assertEqual(json.loads(save.args[1][1]), dict(config, registered=False))

    def test_vm_preparation_with_existing_mold_writes_storage_pcs_hosts_only(self):
        config = {'mode': 'external', 'url': 'https://mold.example:18443'}
        for count in (1, 2, 3):
            self.a.reset_mock()
            rows = [{'index': str(i), 'hostname': f'vm{i}', 'ablecube': f'192.0.2.{i}'} for i in range(1, count + 1)]
            workflows.cluster_apply(self.a, {'cluster': {'type': 'ablestack-vm', 'hosts': rows, 'cloud_center': config}})
            prepared = json.loads(self.a.command.call_args.kwargs['stdin'])['cluster']['clusterConfig']
            self.assertEqual(prepared['ccvm'], {'ip': ''})
            addresses = [row['ablecube'] for row in rows]
            self.assertEqual(list(prepared['pcsCluster'].values()), addresses)
            insert = self.a.tool.call_args_list[0].args[1]
            self.assertNotIn('--ccvm-mngt-ip', insert)
            self.assertEqual(insert[insert.index('--pcs-cluster-list') + 1:], addresses)

    def test_monitoring_reports_services_settings_and_optional_email_in_order(self):
        for email in (False, True):
            with self.subTest(email=email):
                self.log.unlink(missing_ok=True)
                a = adapter()
                a.TASK_LOG = self.log
                a.parse_output.return_value = {'code': 200}
                workflows.monitoring(a, {'smtp': {'enabled': email, 'host': 'smtp.example', 'port': 25,
                                                  'user': 'private-mail-user', 'password': 'private-mail-password'}})
                service_script = '/usr/share/ablestack/ablestack-wall/python/start_services.py'
                services = ['blackbox-exporter', 'node-exporter', 'grafana-server', 'process-exporter',
                            'prometheus', 'netdive-analyzer']
                for action in ('stop', 'start'):
                    a.command.assert_any_call(['python3', service_script, action, '--service', *services],
                                              target='ccvm-mngt', timeout=900)
                labels = ['기존 모니터링 서비스 중지', '모니터링 대상 및 지표 수집 설정 적용', '모니터링 서비스 시작',
                          *(['모니터링 알림 메일 설정 적용'] if email else []), '클러스터 호스트의 구성 상태 저장']
                positions = [self.logs().index(label + ' 작업을 시작합니다.') for label in labels]
                self.assertEqual(positions, sorted(positions))
                for label in labels:
                    self.assertIn(label + ' 작업이 완료되었습니다.', self.logs())
                if not email:
                    self.assertNotIn('메일 설정', self.logs())
                for private in ('private-mail-user', 'private-mail-password', 'smtp.example', '--password'):
                    self.assertNotIn(private, self.logs())

    def test_failed_monitoring_phase_is_not_reported_complete_and_later_steps_do_not_run(self):
        self.a.parse_output.side_effect = [{'code': 200}, RuntimeError('private-command-error')]
        with self.assertRaisesRegex(RuntimeError, 'private-command-error'):
            workflows.monitoring(self.a, {})
        self.assertIn('모니터링 대상 및 지표 수집 설정 적용 작업에 실패했습니다.', self.logs())
        self.assertNotIn('모니터링 대상 및 지표 수집 설정 적용 작업이 완료되었습니다.', self.logs())
        self.assertNotIn('모니터링 서비스 시작 작업', self.logs())
        self.assertNotIn('private-command-error', self.logs())
        self.a.tool.assert_called_once_with('common/center_progress.py', ['wall-reconfigure'], target='cube1', timeout=30)

    def test_unreachable_wall_guest_keeps_all_completion_flags(self):
        self.a.command.side_effect = RuntimeError('guest unavailable')
        with self.assertRaisesRegex(RuntimeError, 'guest unavailable'):
            workflows.monitoring(self.a, {})
        self.a.tool.assert_not_called()

    def test_synchronous_operations_do_not_pollute_json_stdout_with_progress(self):
        self.a.TASK_LOG = None
        output = io.StringIO()
        with redirect_stdout(output):
            operations.checked(self.a, 'local/local_manage.py', ['--create-local-disk'])
        self.assertEqual(output.getvalue(), '')
        self.assertFalse(self.log.exists())


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / 'tasks'
        self.patch = patch.object(tasks, 'DIRECTORY', self.directory)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def start(self, value=None):
        with patch.object(tasks.subprocess, 'Popen', return_value=Mock(pid=os.getpid())) as process:
            state = tasks.start(value or request('scvm/lifecycle', {'action': 'stop', 'secret': 'fixture'}))
        return state, process

    def test_payload_is_private_and_never_put_in_worker_arguments(self):
        state, process = self.start()
        folder = self.directory / state['job_id']
        self.assertEqual((folder / 'request.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertNotIn('fixture', ' '.join(process.call_args.args[0]))
        self.assertNotIn('secret', json.dumps(tasks.snapshot(state['job_id'])))

    def test_failed_command_is_persisted_and_private_input_is_removed(self):
        state, _ = self.start()
        a = adapter()
        with patch.object(operations, 'dispatch', side_effect=RuntimeError('배포 실패')):
            tasks.worker(state['job_id'], a)
        snapshot = tasks.snapshot(state['job_id'])
        self.assertEqual(snapshot['status'], 'failed')
        self.assertEqual(snapshot['steps'][0]['status'], 'failed')
        self.assertFalse((self.directory / state['job_id'] / 'request.json').exists())

    def test_failed_deployment_keeps_the_phase_that_was_running(self):
        state, _ = self.start(request('deploy/run', {'only': ['scvm_prepare'], 'scvm_by_host': {'cube1': {}}}))

        def deploy(*_args, report_phase, **_kwargs):
            report_phase('initialize')
            report_phase('cloudinit')
            running = tasks.snapshot(state['job_id'])['steps'][0]
            self.assertEqual((running['phase'], running['status']), ('cloudinit', 'running'))
            raise RuntimeError('Cloud-init ISO 생성 실패')

        with patch.object(workflows, 'scvm_prepare', side_effect=deploy):
            tasks.worker(state['job_id'], adapter())
        failed = tasks.snapshot(state['job_id'])['steps'][0]
        self.assertEqual((failed['phase'], failed['status']), ('cloudinit', 'failed'))

    def test_progress_is_readable_while_running_and_completion_is_recorded(self):
        state, _ = self.start()
        a = adapter()
        def execute(*_args):
            progress.emit(a, '중간 설정을 적용합니다.')
            running = tasks.snapshot(state['job_id'])
            self.assertEqual(running['status'], 'running')
            self.assertIn('중간 설정을 적용합니다.', running['logs'])
            self.assertNotIn('요청한 작업이 모두 완료되었습니다.', running['logs'])
            return {'code': 200}
        with patch.object(operations, 'dispatch', side_effect=execute):
            tasks.worker(state['job_id'], a)
        completed = tasks.snapshot(state['job_id'])
        self.assertEqual(completed['status'], 'succeeded')
        self.assertEqual(completed['logs'][-1], '요청한 작업이 모두 완료되었습니다.')

    def test_task_ids_cannot_escape_the_private_directory(self):
        for value in ('../state', '/etc/passwd', 'x' * 32):
            with self.subTest(value=value), self.assertRaises(ValueError):
                tasks.snapshot(value)

    def test_only_explicit_progress_messages_are_displayed(self):
        state, _ = self.start()
        (self.directory / state['job_id'] / 'execution.log').write_text(
            'password=fixture\n[ABLESTACK-PROGRESS] 스토리지센터를 구성합니다.\nraw daemon message\n')
        self.assertEqual(tasks.snapshot(state['job_id'])['logs'], ['스토리지센터를 구성합니다.'])

    def test_interrupted_task_is_failed_and_its_private_input_is_removed(self):
        state, _ = self.start()
        with patch.object(tasks.os, 'kill', side_effect=ProcessLookupError):
            result = tasks.snapshot(state['job_id'])
        self.assertEqual(result['status'], 'failed')
        self.assertFalse((self.directory / state['job_id'] / 'request.json').exists())

    def test_worker_start_failure_does_not_leave_a_queued_task_or_private_input(self):
        with patch.object(tasks.subprocess, 'Popen', side_effect=OSError('spawn failed')), self.assertRaises(OSError):
            tasks.start(request('scvm/bootstrap'))
        folder = next(self.directory.iterdir())
        self.assertEqual(json.loads((folder / 'state.json').read_text())['status'], 'failed')
        self.assertFalse((folder / 'request.json').exists())

    def test_zombie_or_reused_pid_is_terminal_and_running_steps_are_failed(self):
        for info in ({'state': 'Z', 'start_time': 'old'}, {'state': 'S', 'start_time': 'different'}):
            with self.subTest(info=info):
                state, _ = self.start()
                folder = self.directory / state['job_id']
                tasks.save(folder / 'worker.json', {'pid': os.getpid(), 'boot_id': tasks.boot_id(), 'start_time': 'old'})
                tasks.save(folder / 'state.json', dict(state, steps=[{'name': 'execute', 'status': 'running'}]))
                with patch.object(tasks, 'process_info', return_value=info):
                    result = tasks.snapshot(state['job_id'])
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['steps'][0]['status'], 'failed')

    def test_missing_worker_metadata_recovers_only_after_startup_grace_period(self):
        state, _ = self.start()
        folder = self.directory / state['job_id']
        (folder / 'worker.json').unlink()
        self.assertEqual(tasks.snapshot(state['job_id'])['status'], 'queued')
        tasks.save(folder / 'state.json', dict(state, created_at='2000-01-01T00:00:00+00:00'))
        self.assertEqual(tasks.snapshot(state['job_id'])['status'], 'failed')

    def test_cancel_verifies_process_and_does_not_unlock_an_active_worker(self):
        state, _ = self.start()
        folder = self.directory / state['job_id']
        tasks.save(folder / 'state.json', dict(state, status='running', worker_version=2))
        command = b'python3\0' + str(ROOT / 'python/react_bridge/bridge.py').encode() + b'\0--worker\0' + state['job_id'].encode() + b'\0'
        with patch.object(Path, 'read_bytes', return_value=command), patch.object(tasks.os, 'kill') as kill:
            result = tasks.cancel(state['job_id'])
        self.assertEqual(result['status'], 'cancelling')
        kill.assert_any_call(os.getpid(), signal.SIGTERM)
        self.assertTrue((folder / 'request.json').exists())
        with patch.object(tasks.os, 'kill', side_effect=ProcessLookupError):
            self.assertEqual(tasks.snapshot(state['job_id'])['status'], 'cancelled')
        self.assertFalse((folder / 'request.json').exists())

    def test_cancel_never_signals_an_unrelated_command_or_running_disk_initialization(self):
        state, _ = self.start()
        with patch.object(Path, 'read_bytes', return_value=b'python3\0unrelated.py\0'), patch.object(tasks.os, 'kill') as kill:
            with self.assertRaisesRegex(RuntimeError, '신원'):
                tasks.cancel(state['job_id'])
        self.assertTrue(all(call.args[1] == 0 for call in kill.call_args_list))
        disk, _ = self.start(request('disk/initialize'))
        with patch.object(tasks.os, 'kill') as kill, self.assertRaisesRegex(ValueError, '초기화'):
            tasks.cancel(disk['job_id'])
        self.assertTrue(all(call.args[1] == 0 for call in kill.call_args_list))

    def test_cancellation_is_terminal_and_operation_lock_is_reusable(self):
        state, _ = self.start()
        folder = self.directory / state['job_id']
        def cancel_during_execution(*_args):
            tasks.save(folder / 'cancel.json', {'requested_at': tasks.now()})
            raise tasks.TaskCancelled()
        with patch.object(operations, 'dispatch', side_effect=cancel_during_execution):
            tasks.worker(state['job_id'], adapter())
        result = tasks.snapshot(state['job_id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['steps'][0]['status'], 'cancelled')
        self.assertFalse((folder / 'request.json').exists())
        next_state, _ = self.start()
        with patch.object(operations, 'dispatch', return_value={'code': 200}):
            tasks.worker(next_state['job_id'], adapter())
        self.assertEqual(tasks.snapshot(next_state['job_id'])['status'], 'succeeded')

    def test_cancel_endpoint_requires_post_and_runs_outside_mutation_queue(self):
        state = {'status': 'cancelling'}
        req = request('_tasks/' + 'a' * 32 + '/cancel')
        self.assertFalse(operations.should_queue(req))
        with patch.object(tasks, 'cancel', return_value=state) as cancel:
            self.assertEqual(operations.dispatch(adapter(), req)['job'], state)
            cancel.assert_called_once_with('a' * 32)
            req['method'] = 'GET'
            with self.assertRaises(ValueError):
                operations.dispatch(adapter(), req)

    def test_failure_response_marks_the_step_failed_before_releasing_lock(self):
        state, _ = self.start()
        a = adapter()
        a.success.side_effect = RuntimeError('설정 실패')
        with patch.object(operations, 'dispatch', return_value={'code': 500}):
            tasks.worker(state['job_id'], a)
        result = tasks.snapshot(state['job_id'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['steps'][0]['status'], 'failed')


class MoldTests(unittest.TestCase):
    def test_plan_validation_never_executes_any_remote_command(self):
        a = adapter()
        value = mold.handle(a, {'path': '/api/v1/mold/bootstrap/plan', 'method': 'POST', 'body': {}})
        self.assertFalse(value['val']['ready'])
        self.assertIn('auth.password', value['val']['missing_inputs'])
        a.command.assert_not_called()

    def test_existing_resource_is_reused_without_creating_a_duplicate(self):
        client = mold.NativeClient.__new__(mold.NativeClient)
        client.call = Mock(return_value={'zone': [{'name': 'Zone', 'id': 'zone-1'}]})
        self.assertEqual(client.resource('listZones', 'zone', 'Zone', 'createZone', {}), {'name': 'Zone', 'id': 'zone-1'})
        client.call.assert_called_once_with('listZones')

    def test_failed_async_mold_job_is_reported_as_failure(self):
        client = mold.NativeClient.__new__(mold.NativeClient)
        client.session = 'fixture'
        responses = [io.BytesIO(b'{"createzoneresponse":{"jobid":"job-1"}}'),
                     io.BytesIO(b'{"queryasyncjobresultresponse":{"jobstatus":2,"jobresult":{"errortext":"zone failed"}}}')]
        client.opener = Mock()
        client.opener.open.side_effect = responses
        with self.assertRaisesRegex(RuntimeError, 'zone failed'):
            client.call('createZone', name='Zone')
        for call in client.opener.open.call_args_list:
            self.assertEqual(call.args[0], 'http://127.0.0.1:8080/client/api')


if __name__ == '__main__':
    unittest.main()
