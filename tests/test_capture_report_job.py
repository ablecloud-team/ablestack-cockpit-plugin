import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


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
word = output / "구축 결과.docx"
with ZipFile(word, "w") as docx:
    docx.writestr("word/document.xml", "<document/>")
print(word)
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
                self.assertEqual(result['word']['filename'], '구축 결과.docx')
                self.assertEqual(Path(result['word']['path']).parent, Path(result['path']).parent)
                self.assertGreater(result['word']['size'], 0)
                self.assertEqual(result['partial'], status == 1)
                temp_config = Path((output / 'run-123/config-path-for-test').read_text())
                self.assertFalse(temp_config.exists())
                self.assertFalse(temp_config.parent.exists())

    def test_existing_config_keeps_relative_evidence_and_passes_operator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            site = root / 'existing site' / 'site.json'
            evidence = site.parent / 'screenshots' / 'fixture.png'
            evidence.parent.mkdir(parents=True)
            evidence.touch()
            setup = json.dumps({
                'deployment_type': 'hci',
                'hosts': [{'name': 'ablecube' + str(index)} for index in range(1, 4)],
                'verification_evidence': [{'png': 'screenshots/fixture.png'}],
            })
            site.write_text(setup, encoding='utf-8')
            launcher = root / 'CaptureReport.sh'
            launcher.write_text(f'''#!{sys.executable}
import json
from pathlib import Path
import sys
from zipfile import ZipFile

site = Path(sys.argv[1])
assert site == Path({str(site)!r})
relative_png = json.loads(site.read_text())["verification_evidence"][0]["png"]
assert (site.parent / relative_png).is_file()
assert sys.argv[2:] == ["--out", {str(root / 'output')!r}, "--operator=-Fixture Operator"]
report = Path(sys.argv[3]) / "report.pptx"
with ZipFile(report, "w") as pptx:
    pptx.writestr("ppt/presentation.xml", "<presentation/>")
print(report)
''', encoding='utf-8')
            launcher.chmod(0o700)
            result = report_job.generate_report({
                'output_directory': str(root / 'output'),
                'config_path': str(site),
                'operator': '-Fixture Operator',
            }, executable=launcher)
            self.assertEqual(result['filename'], 'report.pptx')
            self.assertFalse(result['partial'])
            self.assertNotIn('word', result)
            self.assertEqual(site.read_text(encoding='utf-8'), setup)

    def test_invalid_host_counts_are_rejected_in_both_configuration_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            launcher = root / 'CaptureReport.sh'
            launcher.touch()
            site = root / 'site.json'
            output = root / 'output'
            invalid_counts = (
                ('HCI', 0, 'HCI.*최소 3대'),
                ('hci', 1, 'HCI.*최소 3대'),
                ('hci', 2, 'HCI.*최소 3대'),
                ('vm', 0, 'VM.*최소 1대'),
                ('standalone', 0, 'Standalone.*1대'),
                ('standalone', 2, 'Standalone.*1대'),
            )
            for deployment, count, message in invalid_counts:
                config = {'deployment_type': deployment, 'hosts': [{'name': str(index)} for index in range(count)]}
                site.write_text(json.dumps(config), encoding='utf-8-sig')
                for settings in ({'config': config}, {'config_path': str(site)}):
                    with self.subTest(deployment=deployment, count=count, source=next(iter(settings))), \
                            patch.object(report_job, 'run_report') as run:
                        with self.assertRaisesRegex(ValueError, message):
                            report_job.generate_report({'output_directory': str(output), **settings}, executable=launcher)
                        run.assert_not_called()
                        self.assertFalse(output.exists())

    def test_missing_and_invalid_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertRaisesRegex(ValueError, '설치', report_job.generate_report, {}, root / 'missing')
            report = root / 'plain.pptx'
            report.write_text(json.dumps({'test': 'fixture'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '올바른 PPTX'):
                report_job.report_result(str(report), root.resolve(), 0)

    def test_invalid_word_path_or_content_preserves_powerpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            run = root / 'run'
            run.mkdir()
            pptx = run / 'report.pptx'
            with report_job.ZipFile(pptx, 'w') as archive:
                archive.writestr('ppt/presentation.xml', '<presentation/>')
            external = root / 'other.docx'
            with report_job.ZipFile(external, 'w') as archive:
                archive.writestr('word/document.xml', '<document/>')
            corrupt = run / 'corrupt.docx'
            corrupt.write_text('not an Office file')
            for candidate in (external, corrupt):
                with self.subTest(candidate=candidate.name):
                    result = report_job.report_result(str(pptx), root, 0, str(candidate))
                    self.assertEqual(result['path'], str(pptx))
                    self.assertNotIn('word', result)
                    self.assertIn('Word 보고서', result['word_error'])


if __name__ == '__main__':
    unittest.main()
