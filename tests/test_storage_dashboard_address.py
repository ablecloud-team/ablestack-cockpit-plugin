"""Exercise management dashboard link generation with fixture responses and DNS."""
import importlib.util
import json
from pathlib import Path
import sys
from subprocess import CalledProcessError
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class StorageDashboardAddressTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        properties = Path(temporary.name) / 'tools/properties'
        properties.mkdir(parents=True)
        (properties / 'cluster.json').write_text('{"clusterConfig":{"type":"ablestack-hci"}}')

        ablestack = ModuleType('ablestack')
        ablestack.pluginpath = temporary.name
        ablestack.createReturn = lambda **response: json.dumps(response)
        spec = importlib.util.spec_from_file_location('create_address', ROOT / 'python/url/create_address.py')
        self.addresses = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'ablestack': ablestack, 'requests': ModuleType('requests')}):
            spec.loader.exec_module(self.addresses)

    def test_links_follow_the_active_manager_and_keep_the_reported_port(self):
        for host, port in (('scvm1', 18443), ('scvm2', 8443)):
            manager = {
                'active_name': host + '.manager-id',
                'services': {'dashboard': f'https://{host}:{port}/'},
            }
            with self.subTest(host=host, port=port), \
                 patch.object(self.addresses, 'check_output', return_value=json.dumps(manager)) as ceph, \
                 patch.object(self.addresses.socket, 'gethostbyname', return_value='192.0.2.10') as resolve:
                response = json.loads(self.addresses.storageCenter('storageCenter'))
                self.assertEqual(response['code'], 200)
                self.assertEqual(response['val'], f'https://192.0.2.10:{port}')
                ceph.assert_called_once_with(['ceph', 'mgr', 'dump', '--format', 'json'], text=True, timeout=10)
                resolve.assert_called_once_with(host + '-mngt')

    def test_no_link_is_returned_before_the_dashboard_publishes_an_address(self):
        manager = {'active_name': 'scvm1.manager-id', 'services': {}}
        with patch.object(self.addresses, 'check_output', return_value=json.dumps(manager)):
            response = json.loads(self.addresses.storageCenter('storageCenter'))
        self.assertEqual(response['code'], 500)

    def test_failed_glue_command_reports_the_product_name_in_the_ui_warning(self):
        command = ['ceph', 'mgr', 'dump', '--format', 'json']
        with patch.object(self.addresses, 'check_output', side_effect=CalledProcessError(1, command)) as run:
            response = json.loads(self.addresses.storageCenter('storageCenter'))
        self.assertEqual(response, {
            'code': 500,
            'val': 'Glue 명령어 실행에 실패했습니다.<br>호스트의 Glue 설정 파일을 확인해 주세요.',
        })
        run.assert_called_once_with(command, text=True, timeout=10)

    def test_dashboard_url_prefix_is_kept_as_an_api_base_path(self):
        manager = {'active_name': 'scvm2.manager-id', 'services': {'dashboard': 'https://scvm2:18443/glue/'}}
        with patch.object(self.addresses, 'check_output', return_value=json.dumps(manager)), \
             patch.object(self.addresses.socket, 'gethostbyname', return_value='192.0.2.10'):
            response = json.loads(self.addresses.storageCenter('storageCenter'))
        self.assertEqual(response['val'] + '/api/auth', 'https://192.0.2.10:18443/glue/api/auth')

    def test_powerflex_dashboard_uses_its_ingress_address(self):
        self.addresses.os_type = 'powerflex'
        self.addresses.json_data['clusterConfig']['pfmp'] = {'ingress_ip': '192.0.2.20'}
        with patch.object(self.addresses, 'check_output') as ceph:
            response = json.loads(self.addresses.storageCenter('storageCenter'))
        self.assertEqual(response['val'], 'https://192.0.2.20')
        ceph.assert_not_called()

    def test_storage_vm_cockpit_address_uses_19090_independently_of_ceph(self):
        with patch.object(self.addresses.socket, 'gethostbyname', return_value='192.0.2.10') as resolve, \
             patch.object(self.addresses, 'check_output') as ceph:
            response = json.loads(self.addresses.storageCenter('storageCenterVm'))
        self.assertEqual(response['val'], 'https://192.0.2.10:19090')
        resolve.assert_called_once_with('scvm-mngt')
        ceph.assert_not_called()

    def test_cloud_center_shortcut_probes_and_returns_the_https_management_address(self):
        url = 'https://192.0.2.30:18443'
        with patch.object(self.addresses.socket, 'gethostbyname', return_value='192.0.2.30') as resolve, \
             patch.object(self.addresses.requests, 'Session', create=True) as session_factory:
            response = json.loads(self.addresses.cloudCenter('cloudCenter'))
        session = session_factory.return_value.__enter__.return_value
        self.assertEqual(response, {'code': 200, 'val': url, 'retname': 'cloudCenter'})
        resolve.assert_called_once_with('ccvm-mngt')
        self.assertIs(session.trust_env, False)
        session.get.assert_called_once_with(url, timeout=3, stream=True, verify=False, allow_redirects=False)
        session.get.return_value.__enter__.return_value.raise_for_status.assert_called_once_with()

    def test_wall_center_shortcut_probes_and_returns_the_https_login_address(self):
        url = 'https://192.0.2.30:18081/login'
        with patch.object(self.addresses.socket, 'gethostbyname', return_value='192.0.2.30') as resolve, \
             patch.object(self.addresses.requests, 'get', create=True) as get:
            response = json.loads(self.addresses.wallCenter('wallCenter'))
        self.assertEqual(response, {'code': 200, 'val': url, 'retname': 'wallCenter'})
        resolve.assert_called_once_with('ccvm-mngt')
        get.assert_called_once_with(url, verify=False, timeout=3)


if __name__ == '__main__':
    unittest.main()
