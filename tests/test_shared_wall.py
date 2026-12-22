import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'python' / part) for part in ('common', 'react_bridge', 'vm')]

from wall_monitoring_profile import profile_revision, validate_profile
import wall_monitoring_register as registrar
from shared_wall import shared_registration, shared_wall_configured


def example(kind='ablestack-hci'):
    return validate_profile({'version': 1, 'cluster_id': 'b' * 64, 'type': kind, 'name': '확장 클러스터',
                             'wall': 'https://192.0.2.10:18081',
                             'cube': ['192.0.2.21', '192.0.2.22', '192.0.2.23'],
                             'scvm': ['192.0.2.31', '192.0.2.32', '192.0.2.33'] if kind == 'ablestack-hci' else []})


class SharedWallTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.wall = self.directory / 'wall'
        self.config_path = self.directory / 'prometheus.yml'
        self.config = {'scrape_configs': [
            {'job_name': 'ccvm', 'static_configs': [{'targets': ['192.0.2.10:13003']}]},
            {'job_name': 'cube', 'static_configs': [{'targets': ['192.0.2.1:13003']}]},
            {'job_name': 'scvm', 'static_configs': [{'targets': ['192.0.2.11:13003']}]},
        ]}
        self.config_path.write_text(yaml.safe_dump(self.config))

    def test_hci_registration_is_additive_and_can_be_retried_without_reload(self):
        profile = example()
        with patch.object(registrar.subprocess, 'run') as config_check, \
             patch.object(registrar, 'reload_prometheus') as reload, patch.object(registrar, 'check_targets') as check:
            first = registrar.register(profile, self.directory, self.wall)
            self.assertEqual(registrar.register(profile, self.directory, self.wall), first)
        self.assertEqual(first['revision'], profile_revision(profile))
        self.assertEqual(config_check.call_count, 1)
        self.assertEqual(reload.call_count, 1)
        self.assertEqual(check.call_count, 2)
        jobs = yaml.safe_load(self.config_path.read_text())['scrape_configs']
        self.assertEqual(jobs[0], self.config['scrape_configs'][0])
        for current, original in zip(jobs[:3], self.config['scrape_configs']):
            self.assertEqual(current['static_configs'], original['static_configs'])
        self.assertEqual(jobs[-1]['job_name'], registrar.GLUE_JOB)

    def test_vm_adds_only_cube_targets_and_failed_scrapes_roll_back(self):
        profile = example('ablestack-vm')
        with patch.object(registrar.subprocess, 'run'), patch.object(registrar, 'reload_prometheus') as reload, \
             patch.object(registrar, 'check_targets', side_effect=RuntimeError('scrape unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'scrape unavailable'):
                registrar.register(profile, self.directory, self.wall)
        self.assertEqual(reload.call_count, 2)
        self.assertEqual(yaml.safe_load(self.config_path.read_text()), self.config)
        self.assertEqual(list(self.wall.glob('targets.d/**/*.json')), [])
        pending = copy.deepcopy(self.config)
        _, files = registrar.deployment_plan(profile, pending, self.directory, self.wall)
        self.assertEqual({path.name for path in files}, {'cube.json'})
        self.assertEqual(len(pending['scrape_configs']), len(self.config['scrape_configs']))

    def test_legacy_registered_targets_keep_existing_cluster_labels(self):
        profile = example()
        jobs = self.config['scrape_configs']
        for index, name in ((1, 'cube'), (2, 'scvm')):
            jobs[index]['static_configs'].append({'targets': [f'{ip}:13003' for ip in profile[name]],
                                                  'labels': {'cluster': 'existing'}})
        jobs.append({'job_name': registrar.GLUE_JOB, 'static_configs': [{
            'targets': [f'{ip}:9095' for ip in profile['scvm']],
            'labels': {'wall_cluster_id': 'existing', 'wall_cluster_name': '운영 중인 수집 대상'},
        }]})
        config = copy.deepcopy(self.config)
        label, files = registrar.deployment_plan(profile, config, self.directory, self.wall)
        self.assertEqual((label, files, config), ('existing', {}, self.config))

    def test_conflicting_targets_and_forged_addresses_are_rejected(self):
        profile = example()
        self.config['scrape_configs'][1]['static_configs'].append({'targets': ['192.0.2.21:13003']})
        with self.assertRaisesRegex(ValueError, '이미'):
            registrar.deployment_plan(profile, self.config, self.directory, self.wall)
        for address in ('localhost', '127.0.0.1', '169.254.169.254', '192.0.2.21:80'):
            invalid = dict(profile, cube=[address, *profile['cube'][1:]])
            with self.subTest(address=address), self.assertRaises(ValueError):
                validate_profile(invalid)

    def test_confirmation_is_bound_to_mold_and_the_current_targets(self):
        profile = example()
        cluster = {'type': profile['type'], 'hosts': [dict(ablecube=cube, scvmMngt=scvm)
                   for cube, scvm in zip(profile['cube'], profile['scvm'])]}
        center = {'registered': True, 'mode': 'external', 'url': 'https://192.0.2.10:18443'}
        adapter = Mock()
        adapter.cluster.return_value = cluster
        adapter.props.return_value = {'cloud_center': center}
        receipt = {'version': 1, 'wall': profile['wall'], 'revision': profile_revision(profile)}
        with patch('shared_wall.management_profile', return_value=profile), patch('workflows.update_center_progress') as update:
            shared_registration(adapter, {'action': 'confirm', 'receipt': receipt})
            with self.assertRaisesRegex(ValueError, '등록 확인서'):
                shared_registration(adapter, {'action': 'confirm', 'receipt': dict(receipt, revision='expired')})
        self.assertEqual(update.call_count, 1)
        stored = json.loads(update.call_args.args[-1])
        settings = {'monitoring': {'shared_wall': stored}}
        self.assertTrue(shared_wall_configured(cluster, settings, center))
        self.assertFalse(shared_wall_configured(cluster, settings, dict(center, url='https://192.0.2.100:18443')))
        cluster['hosts'][0]['ablecube'] = '192.0.2.24'
        self.assertFalse(shared_wall_configured(cluster, settings, center))


if __name__ == '__main__':
    unittest.main()
