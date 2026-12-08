import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    'capture_report_job', Path(__file__).resolve().parents[1] / 'python/report/capture_report_job.py')
report_job = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report_job)


class CaptureReportJobTests(unittest.TestCase):
    def test_success_and_partial_reports_use_private_configuration_and_requested_path(self):
        for status in (0, 1):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                launcher = root / 'CaptureReport.sh'
                launcher.write_text(f'''#!{sys.executable}
import json
from pathlib import Path
import stat
import sys
from zipfile import ZipFile

config = Path(sys.argv[1])
assert stat.S_IMODE(config.stat().st_mode) == 0o600
assert json.loads(config.read_text())["accounts"]["wall"]["password"] == "fixture-password"
assert sys.argv[2] == "--out"
output = Path(sys.argv[3]) / "run-123"
output.mkdir()
(output / "config-path-for-test").write_text(str(config))
report = output / "구축 결과.pptx"
with ZipFile(report, "w") as pptx:
    pptx.writestr("ppt/presentation.xml", "<presentation/>")
print(report)
sys.exit({status})
''', encoding='utf-8')
                launcher.chmod(0o700)
                output = root / '보고서 저장'
                request = {
                    'output_directory': str(output),
                    'config': {'accounts': {'wall': {'password': 'fixture-password'}}},
                }
                result = report_job.generate_report(request, executable=launcher)
                self.assertEqual(Path(result['path']).parent.parent, output.resolve())
                self.assertEqual(result['filename'], '구축 결과.pptx')
                self.assertEqual(result['partial'], status == 1)
                temp_config = Path((output / 'run-123/config-path-for-test').read_text())
                self.assertFalse(temp_config.exists())
                self.assertFalse(temp_config.parent.exists())

    def test_missing_and_invalid_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertRaisesRegex(ValueError, '설치', report_job.generate_report, {}, root / 'missing')
            report = root / 'plain.pptx'
            report.write_text(json.dumps({'test': 'fixture'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '올바른 PPTX'):
                report_job.report_result(str(report), root.resolve(), 0)


if __name__ == '__main__':
    unittest.main()
