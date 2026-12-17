import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location('center_progress', Path(__file__).resolve().parents[1] /
                                              'python/common/center_progress.py')
progress = importlib.util.module_from_spec(spec)
spec.loader.exec_module(progress)


class CenterProgressTests(unittest.TestCase):
    def test_external_mode_update_preserves_local_completion_and_host_settings(self):
        existing = {'bootstrap': {'scvm': 'true', 'ccvm': 'true'}, 'monitoring': {'wall': 'true'}, 'ui': {'example': True}}
        cloud_center = {'mode': 'external', 'name': '운영 클러스터', 'url': 'https://mold.example.test:18443', 'registered': False}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'ablestack.json'
            path.write_text(json.dumps(existing))
            progress.center_update(path, 'cloud-center-config', json.dumps(cloud_center))
            self.assertEqual(json.loads(path.read_text()), dict(existing, cloud_center=cloud_center))

    def test_center_updates_keep_other_components_and_local_settings(self):
        settings = {'bootstrap': {'scvm': 'true', 'ccvm': 'true', 'pfmp': 'true',
                                  'gfs_configure': 'true', 'local_configure': 'true'},
                    'monitoring': {'wall': 'true'}, 'gfs': {'journal_size_mb': 256},
                    'deployment_identity': {'scvm': 'old-fsid', 'ccvm': 'old-install'}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'ablestack.json'
            expected = {
                'scvm-redeploy': ('false', 'true', 'true'),
                'ccvm-redeploy': ('true', 'false', 'false'),
                'wall-reconfigure': ('true', 'true', 'false'),
            }
            for operation, flags in expected.items():
                with self.subTest(operation=operation):
                    path.write_text(json.dumps(settings))
                    path.chmod(0o600)
                    updated = progress.center_update(path, operation)
                    boot = updated['bootstrap']
                    self.assertEqual((boot['scvm'], boot['ccvm'], updated['monitoring']['wall']), flags)
                    for key in ('pfmp', 'gfs_configure', 'local_configure'):
                        self.assertEqual(boot[key], 'true')
                    self.assertEqual(updated['gfs'], settings['gfs'])
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(json.loads(path.read_text()), updated)
            progress.center_update(path, 'scvm-redeploy')
            updated = progress.center_update(path, 'scvm-complete', 'new-fsid')
            self.assertEqual(updated['deployment_identity'], {'scvm': 'new-fsid', 'ccvm': 'old-install'})
            self.assertEqual(updated['bootstrap']['scvm'], 'true')


if __name__ == '__main__':
    unittest.main()
