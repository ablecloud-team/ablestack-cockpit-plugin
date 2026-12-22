"""Run the real jumbo probe with a stub ping, and verify bootstrap gates without any host/VM changes."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'python/bootstrap'))
import center_bootstrap as bootstrap
import jumbo_precheck as jumbo
import scvm_reconfigure as reconfigure

HOSTS = '''127.0.0.1 localhost
# 192.0.2.99 pn-comment
192.0.2.11 cube1 ablecube
192.0.2.21 scvm1-mngt scvm-mngt
192.0.2.22 scvm2-mngt
198.51.100.1 pn-ablecube1 pn-ablecube
198.51.100.11 scvm1 scvm
198.51.100.12\tscvm2 # other SCVM
203.0.113.11 cn-scvm1 cn-scvm
203.0.113.12 cn-scvm2
203.0.113.12 cn-scvm2 # duplicate address
'''


class FakeClient:
    def __init__(self, environment, bootstrap_code=0):
        self.environment = environment
        self.bootstrap_code = bootstrap_code
        self.events = []

    def upload(self, target, source, destination):
        self.events.append(('upload', target, Path(source).name, destination))

    def execute(self, target, argv, **options):
        if argv == ['ceph', 'fsid'] or argv == ['python3', '-c', bootstrap.CCVM_RECORD_ID]:
            self.events.append(('identity', target, argv))
            result = subprocess.CompletedProcess(argv, 0, b'7275a4d8-f200-11f1-af7c-0024816b756c\n', b'')
        elif '-c' in argv and argv[0] == 'python3':
            self.events.append(('probe', target, argv, options['timeout']))
            record_waits = '''
import os
import time

original_sleep = time.sleep

def record_wait(seconds):
    # Keep the subprocess timeout polling on the real clock.
    if seconds < 1:
        return original_sleep(seconds)
    with open(os.environ['TEST_JUMBO_WAITS'], 'a') as waits:
        waits.write(str(seconds) + '\\n')

time.sleep = record_wait
'''
            result = subprocess.run([sys.executable, *argv[1:-1], record_waits + argv[-1]], input=options['stdin'],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.environment, timeout=15)
        elif '/root/bootstrap.sh' in argv:
            self.events.append(('bootstrap', target, argv))
            result = subprocess.CompletedProcess(argv, self.bootstrap_code,
                b'private command output: password=must-not-reach-the-browser\n' +
                (jumbo.PREFIX + '데이터베이스 구성 단계\n').encode(), b'private diagnostic\n')
        else:
            self.events.append(('status', target, argv))
            result = subprocess.CompletedProcess(argv, 0, b'{"code":200}', b'')
        for channel in ('stdout', 'stderr'):
            sink = options.get(channel)
            if sink:
                data = getattr(result, channel)
                for index in range(0, len(data), 7):
                    sink.write(data[index:index + 7])
                    sink.flush()
        return result


class CenterBootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='center-bootstrap-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.hosts_file = self.root / 'hosts'
        self.hosts_file.write_text(HOSTS)
        self.plugin = self.root / 'plugin'
        (self.plugin / 'tools/properties').mkdir(parents=True)
        self.profile = {'clusterConfig': {'type': 'ablestack-hci', 'hosts': [{'hostname': 'cube1'}, {'hostname': 'cube2'}]}}
        self.save_profile()
        self.pings = self.root / 'pings.jsonl'
        self.pings.touch()
        self.waits = self.root / 'waits'
        self.waits.touch()
        ping = self.root / 'ping'
        ping.write_text('#!' + sys.executable + '\n' + '''
import json, os, sys
from pathlib import Path
path = Path(os.environ['TEST_JUMBO_PINGS'])
args = sys.argv[1:]
address = args[-1]
with path.open('ab', buffering=0) as log:
    log.write((json.dumps(args) + '\\n').encode())
attempt = sum(json.loads(line)[-1] == address for line in path.read_text().splitlines())
failed = address == os.environ.get('TEST_JUMBO_FAIL_IP') and attempt <= int(os.environ.get('TEST_JUMBO_FAIL_COUNT', 0))
sys.exit(1 if failed else 0)
''')
        ping.chmod(0o755)
        self.environment = dict(os.environ, PATH=str(self.root) + ':' + os.environ.get('PATH', ''),
                                TEST_JUMBO_PINGS=str(self.pings), TEST_JUMBO_WAITS=str(self.waits))

    def save_profile(self):
        (self.plugin / 'tools/properties/cluster.json').write_text(json.dumps(self.profile))

    def configure(self, client, kind='scvm'):
        output, logfile = io.StringIO(), io.BytesIO()
        with contextlib.redirect_stdout(output):
            bootstrap.configure_center(kind, 'hv', client, self.plugin, logfile, self.hosts_file)
        return output.getvalue(), logfile.getvalue()

    def test_target_selection_ignores_comments_management_aliases_and_duplicate_ips(self):
        targets = jumbo.storage_targets(HOSTS + '''
192.0.2.31 ccvm ccvm-mngt
198.51.100.31 pn-ccvm
203.0.113.31 cn-scvm-cloud ccvm
198.51.100.32 pn-cloud
198.51.100.32 CCVM-STANDBY
''')
        self.assertEqual(list(targets), ['198.51.100.1', '198.51.100.11', '198.51.100.12', '203.0.113.11', '203.0.113.12'])
        self.assertEqual(targets['198.51.100.11'], ['scvm1', 'scvm'])
        self.assertEqual(targets['203.0.113.12'], ['cn-scvm2'])

    def test_every_address_receives_three_non_fragmenting_probes_from_only_the_local_scvm(self):
        self.hosts_file.write_text(HOSTS + '198.51.100.31 pn-ccvm\n')
        client = FakeClient(self.environment)
        output, logfile = self.configure(client)
        self.assertEqual([event[0] for event in client.events], ['probe', 'upload', 'bootstrap', 'identity', 'status', 'status'])
        for event in client.events[-2:]:
            self.assertEqual(event[2][-2:], ['scvm-complete', '7275a4d8-f200-11f1-af7c-0024816b756c'])
        self.assertEqual(client.events[0][1], 'scvm')
        calls = [json.loads(line) for line in self.pings.read_text().splitlines()]
        self.assertEqual(len(calls), 15)
        self.assertEqual(self.waits.read_text(), '')
        for address in jumbo.storage_targets(HOSTS):
            self.assertEqual(sum(call[-1] == address for call in calls), 3)
        self.assertTrue(all(call[:-1] == ['-n', '-M', 'do', '-s', '8972', '-c', '1', '-W', '2'] for call in calls))
        self.assertIn('스토리지 네트워크 통신을 확인합니다.', output)
        self.assertIn('스토리지 네트워크 통신 검사가 정상적으로 완료되었습니다.', output)
        for address in jumbo.storage_targets(HOSTS):
            self.assertNotIn(address, output)
        self.assertNotIn('응답', output)
        self.assertIn('구성이 완료되었습니다', output)
        self.assertNotIn('password=', output)
        self.assertIn(b'password=must-not-reach-the-browser', logfile)

    def test_bond_profiles_choose_the_non_fragmenting_ping_size_for_each_network(self):
        for role, mtu in (('pn', 8900), ('cn', 1500)):
            (self.root / f'ablestack-storage-{role}.nmconnection').write_text(f'[ethernet]\nmtu={mtu}\n')

        with patch.dict(os.environ, self.environment), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(jumbo.check_jumbo(HOSTS, profiles=self.root), 0)

        calls = [json.loads(line) for line in self.pings.read_text().splitlines()]
        self.assertEqual(len(calls), 15)
        for call in calls:
            payload = '1472' if call[-1].startswith('203.0.113.') else '8872'
            self.assertEqual(call[:-1], ['-n', '-M', 'do', '-s', payload, '-c', '1', '-W', '2'])

    def test_a_recovered_jumbo_check_continues_to_bootstrap_without_waiting_again(self):
        self.environment['TEST_JUMBO_FAIL_IP'] = '203.0.113.12'
        for retries in (1, 3):
            with self.subTest(retries=retries):
                self.pings.write_text('')
                self.waits.write_text('')
                self.environment['TEST_JUMBO_FAIL_COUNT'] = str((retries - 1) * 3 + 1)
                client = FakeClient(self.environment)
                output, _ = self.configure(client)
                self.assertEqual(self.waits.read_text().splitlines(), ['10'] * retries)
                self.assertEqual(len(self.pings.read_text().splitlines()), 15 * (retries + 1))
                self.assertEqual([event[0] for event in client.events], ['probe', 'upload', 'bootstrap', 'identity', 'status', 'status'])
                wait = f'10초간 기다린 뒤 다시 검사합니다. ({retries}/3)'
                self.assertLess(output.index(wait), output.index('통신 검사가 정상적으로 완료되었습니다'))
                self.assertNotIn('통신 실패', output)

    def test_failed_rechecks_block_bootstrap_and_completion_flags(self):
        self.environment['TEST_JUMBO_FAIL_IP'] = '203.0.113.12'
        self.environment['TEST_JUMBO_FAIL_COUNT'] = '12'
        client = FakeClient(self.environment)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaisesRegex(RuntimeError, '구성은 실행하지 않았습니다'):
            bootstrap.configure_center('scvm', 'hv', client, self.plugin, io.BytesIO(), self.hosts_file)
        self.assertEqual([event[0] for event in client.events], ['probe'])
        self.assertEqual(self.waits.read_text().splitlines(), ['10', '10', '10'])
        self.assertEqual(len(self.pings.read_text().splitlines()), 60)
        for attempt in range(1, 4):
            self.assertLess(output.getvalue().index(f'10초간 기다린 뒤 다시 검사합니다. ({attempt}/3)'),
                            output.getvalue().index('통신 실패:'))
        self.assertIn('cn-scvm2 (203.0.113.12)', output.getvalue())
        self.assertNotIn('응답', output.getvalue())
        self.assertNotIn('통신 검사가 정상적으로 완료되었습니다', output.getvalue())
        self.assertIn('1. 스토리지 네트워크', output.getvalue())
        self.assertIn('2. 일부 스토리지센터 가상머신이 아직 배포 중', output.getvalue())
        self.assertIn('3. 케이블 연결이나 스위치 포트 설정', output.getvalue())
        self.assertIn('잠시 후 스토리지센터 구성하기를 다시 실행', output.getvalue())
        self.assertIn('같은 증상이 계속 반복되면', output.getvalue())
        self.assertNotIn('구성이 완료되었습니다', output.getvalue())

    def test_empty_or_incomplete_hosts_never_skip_the_jumbo_gate(self):
        for content in ('', '192.0.2.21 scvm1-mngt', '198.51.100.11 scvm1'):
            with self.subTest(content=content):
                self.hosts_file.write_text(content)
                client = FakeClient(self.environment)
                with self.assertRaises(ValueError):
                    self.configure(client)
                self.assertEqual(client.events, [])

    def test_bootstrap_failure_does_not_mark_configuration_complete(self):
        client = FakeClient(self.environment, bootstrap_code=1)
        with self.assertRaisesRegex(RuntimeError, '구성 스크립트가 실패'):
            self.configure(client)
        self.assertEqual([event[0] for event in client.events], ['probe', 'upload', 'bootstrap'])

    def test_cloud_bootstrap_streams_progress_without_running_storage_pings(self):
        client = FakeClient(self.environment)
        output, _ = self.configure(client, 'ccvm')
        self.assertEqual(self.pings.read_text(), '')
        self.assertEqual(client.events[0], ('upload', 'ccvm', 'ccvm_bootstrap.sh', '/root/bootstrap.sh'))
        self.assertEqual(client.events[1][2][-1], 'hv')
        self.assertIn('데이터베이스 구성 단계', output)
        self.assertEqual([event[1] for event in client.events if event[0] == 'status'], ['cube1', 'cube2'])
        self.assertEqual(client.events[3][2][-2:], ['ccvm-complete', '7275a4d8-f200-11f1-af7c-0024816b756c'])

    def test_first_install_saves_completion_if_optional_identity_lookup_fails(self):
        class MissingIdentity(FakeClient):
            def execute(self, target, argv, **options):
                if argv in (['ceph', 'fsid'], ['python3', '-c', bootstrap.CCVM_RECORD_ID]):
                    raise RuntimeError('optional identity lookup unavailable')
                return super().execute(target, argv, **options)

        for kind in ('scvm', 'ccvm'):
            with self.subTest(kind=kind):
                client = MissingIdentity(self.environment)
                output, _ = self.configure(client, kind)
                self.assertIn('설치 식별자를 조회하지 못했습니다. 구성 완료 상태를 저장합니다.', output)
                self.assertEqual([event[2][-2:] for event in client.events if event[0] == 'status'],
                                 [[kind + '-complete', ''], [kind + '-complete', '']])

    def test_jumbo_probe_transport_failure_never_uploads_or_runs_the_bootstrap(self):
        class UnreachableClient(FakeClient):
            def execute(self, target, argv, **options):
                self.events.append(('probe', target))
                raise RuntimeError('SCVM agent unavailable')
        client = UnreachableClient(self.environment)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaisesRegex(RuntimeError, 'SCVM agent unavailable'):
            bootstrap.configure_center('scvm', 'hv', client, self.plugin, io.BytesIO(), self.hosts_file)
        self.assertEqual(client.events, [('probe', 'scvm')])
        self.assertIn('아직 배포 중', output.getvalue())
        self.assertIn('잠시 후', output.getvalue())

    def test_an_existing_bootstrap_lock_reports_running_instead_of_marking_complete(self):
        client = FakeClient(self.environment, bootstrap_code=75)
        with self.assertRaisesRegex(RuntimeError, '이미 스토리지센터를 구성'):
            self.configure(client)
        self.assertFalse(any(event[0] == 'status' for event in client.events))

    def test_powerflex_keeps_its_own_bootstrap_script(self):
        self.profile['clusterConfig']['type'] = 'powerflex'
        self.save_profile()
        client = FakeClient(self.environment)
        self.configure(client)
        self.assertEqual(client.events[1][2], 'scvm_pf_bootstrap.sh')

    def test_reconfigure_validates_the_fsid_before_any_cleanup_and_bootstraps_after_all_nodes(self):
        fsid = '12345678-abcd-4321-9876-0123456789ab'
        targets = [('cube1', 'host'), ('cube2', 'host'), ('scvm2', 'scvm'), ('scvm1', 'scvm')]
        client = FakeClient(self.environment)
        def clean(_client, node, arguments, _logfile):
            client.events.append(('clean', node, arguments))
        with patch.object(bootstrap, 'reconfigure_plan', return_value=(fsid, targets, '/properties', None)), \
                patch.object(bootstrap, 'node_operation', side_effect=clean):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, 'FSID가 확인 시점과 다릅니다'):
                    bootstrap.configure_center('scvm', 'hv', client, self.plugin, io.BytesIO(), self.hosts_file,
                                               reconfigure_fsid='')
                self.assertEqual([event[0] for event in client.events], ['probe'])
                client.events.clear()
                bootstrap.configure_center('scvm', 'hv', client, self.plugin, io.BytesIO(), self.hosts_file,
                                           reconfigure_fsid=fsid)
        self.assertEqual(client.events[1:5], [('clean', node, ['clean', role, '/properties', fsid])
                                             for node, role in targets])
        self.assertEqual([event[0] for event in client.events[5:]], ['upload', 'bootstrap', 'identity', 'status', 'status'])

    def test_reconfigure_plan_checks_every_host_and_scvm_and_refuses_existing_osds(self):
        fsid = '12345678-abcd-4321-9876-0123456789ab'
        profile = self.profile['clusterConfig']
        for index, row in enumerate(profile['hosts'], 1):
            row['index'] = str(index)
        client = Mock()
        def inspect(_client, node, args):
            self.assertEqual(args[0], 'inspect')
            return json.dumps({'daemon_fsids': [fsid] if node == 'scvm1' else [],
                               'configs': {'ceph.conf': [fsid]}, 'has_monitor': node == 'scvm1'})
        with patch.object(reconfigure, 'node_operation', side_effect=inspect) as operation:
            client.execute.return_value = subprocess.CompletedProcess([], 0, json.dumps({
                'fsid': fsid, 'osds': [{'osd': 0}], 'pools': []}).encode(), b'')
            with self.assertRaisesRegex(ValueError, '기존 OSD'):
                reconfigure.reconfigure_plan(client, profile, self.plugin)
            self.assertEqual({call.args[1] for call in operation.call_args_list},
                             {'cube1', 'cube2', 'scvm1', 'scvm2'})
            client.execute.return_value = subprocess.CompletedProcess([], 0, json.dumps({
                'fsid': fsid, 'osds': [], 'pools': []}).encode(), b'')
            self.assertEqual(reconfigure.reconfigure_plan(client, profile, self.plugin)[:2],
                             (fsid, [('cube1', 'host'), ('cube2', 'host'), ('scvm2', 'scvm'), ('scvm1', 'scvm')]))

    def test_cleanup_preserves_files_outside_the_confirmed_glue_configuration(self):
        config = self.root / 'ceph'
        config.mkdir()
        fsid = '12345678-abcd-4321-9876-0123456789ab'
        for name in ('ceph.conf', 'ceph.conf_'):
            (config / name).write_text(f'[global]\nfsid = {fsid}\n')
        (config / 'ceph.client.admin.keyring').touch()
        (config / 'rbdmap').touch()
        inventory = {'daemon_fsids': [fsid], 'configs': {name: [fsid] for name in ('ceph.conf', 'ceph.conf_')}}
        with patch.object(reconfigure, 'CONFIG_DIR', config), \
                patch.object(reconfigure, 'inspect_node', side_effect=[inventory, {'daemon_fsids': [], 'configs': {}}]), \
                patch.object(reconfigure.subprocess, 'run') as command:
            reconfigure.clean_node('scvm', '/properties', fsid)
        command.assert_called_once_with(['cephadm', 'rm-cluster', '--force', '--fsid', fsid], check=True, timeout=100)
        self.assertEqual([entry.name for entry in config.iterdir()], ['rbdmap'])

    def test_process_exporter_can_reuse_configuration_from_previous_bootstrap(self):
        source = (REPO / 'shell/host/scvm_bootstrap.sh').read_text()
        preparation = source.split("<<'PROCESS_EXPORTER'\n", 1)[1].split('\nPROCESS_EXPORTER', 1)[0]
        preparation = preparation.replace('/usr/share/ablestack/ablestack-wall/process-exporter', str(self.root))
        template = self.root / 'scvm_process.yml'
        active = self.root / 'process.yml'
        template.write_text('scvm process configuration')
        subprocess.run(['bash', '-c', preparation], check=True)
        self.assertEqual(active.read_text(), template.read_text())
        template.unlink()
        subprocess.run(['bash', '-c', preparation], check=True)
        active.unlink()
        result = subprocess.run(['bash', '-c', preparation], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('오류 원인:', result.stdout)

    def test_glue_bootstrap_uses_the_key_only_cephadm_account(self):
        source = (REPO / 'shell/host/scvm_bootstrap.sh').read_text()
        cephadm_account = next(line for line in source.splitlines() if line.startswith('cephadm_user='))
        start = source.index('cephadm --image ')
        stop = source.index('\nprogress ', start)
        fixture = """
cephadm() {
  while [ "$#" -gt 1 ]; do
    if [ "$1" = "--ssh-user" ]; then
      test "$2" = "ablestack-cephadm"
      return
    fi
    shift
  done
  return 1
}
cluster_host_lines() {
  printf '%s\n' '192.0.2.21 scvm' '198.51.100.21 cn-scvm'
}
image=fixture
conffile=fixture
"""
        subprocess.run(['bash', '-c', fixture + cephadm_account + '\n' + source[start:stop]], check=True)

    def test_cephadm_account_preparation_checks_sudoers_without_using_pam(self):
        source = (REPO / 'shell/host/scvm_bootstrap.sh').read_text()
        preparation = source.split("<<'CEPHADM_SSH'\n", 1)[1].split('\nCEPHADM_SSH', 1)[0]
        preparation = preparation.replace('/root/.ssh/id_rsa.pub', './id_rsa.pub')
        preparation = preparation.replace('/etc/sudoers.d/', './sudoers.d/')
        (self.root / 'id_rsa.pub').write_text('fixture key\n')
        (self.root / 'home/.ssh').mkdir(parents=True)
        (self.root / 'home/.ssh/authorized_keys').write_text('fixture key\n')
        (self.root / 'sudoers.d').mkdir()
        fixture = """
id() { test "$*" = '-u ablestack-cephadm'; }
getent() { printf '%s\\n' 'ablestack-cephadm:x:1001:1001::./home:/bin/bash'; }
runuser() { printf 'runuser\\n' >> trace; return 1; }
sudo() { printf 'sudo\\n' >> trace; return 1; }
visudo() {
  case "$1" in
    -cf) printf 'visudo staged\\n' >> trace
         grep -Fxq 'ablestack-cephadm ALL=(ALL) NOPASSWD:ALL' "$2" ;;
    -c) printf 'visudo installed\\n' >> trace
        test -r ./sudoers.d/90-ablestack-cephadm && test ! -e deny-policy ;;
    *) return 1 ;;
  esac
}
"""
        command = ['bash', '-c', fixture + preparation, 'prepare', 'ablestack-cephadm']
        for _ in range(2):
            subprocess.run(command, cwd=self.root, check=True)
        self.assertEqual((self.root / 'trace').read_text().splitlines(),
                         ['visudo staged', 'visudo installed', 'visudo installed'])
        self.assertEqual((self.root / 'sudoers.d/90-ablestack-cephadm').stat().st_mode & 0o777, 0o440)
        (self.root / 'deny-policy').touch()
        failure = subprocess.run(command, cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn('Glue 자동화 계정 sudoers 설정', failure.stdout)

    def test_progress_filter_handles_split_utf8_and_unterminated_lines_without_exposing_raw_output(self):
        logfile, output = io.BytesIO(), io.StringIO()
        stream = bootstrap.ProgressStream(logfile)
        data = ('private password\n' + jumbo.PREFIX + '점보 프레임 검사\n' + jumbo.PREFIX + '완료').encode()
        with contextlib.redirect_stdout(output):
            for byte in data:
                stream.write(bytes([byte]))
            stream.finish()
        self.assertEqual(logfile.getvalue(), data)
        self.assertEqual(output.getvalue(), jumbo.PREFIX + '점보 프레임 검사\n' + jumbo.PREFIX + '완료\n')

    def test_shell_scripts_stop_and_report_the_stage_on_an_error(self):
        for kind, marker in (('scvm', "progress 'Glue"), ('ccvm', 'os_type=')):
            with self.subTest(kind=kind):
                source = (REPO / 'shell/host' / (kind + '_bootstrap.sh')).read_text()
                header = source[:source.index(marker)]
                program = header + "\nprogress '검증 단계'\nfalse\nprogress '잘못된 완료 메시지'\n"
                result = subprocess.run(['bash', '-c', program], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('오류: 검증 단계', result.stdout)
                self.assertNotIn('잘못된 완료 메시지', result.stdout)

    def test_bootstrap_host_lists_ignore_hosts_comments_and_repeated_addresses(self):
        for kind in ('scvm', 'ccvm'):
            with self.subTest(kind=kind):
                source = (REPO / 'shell/host' / (kind + '_bootstrap.sh')).read_text()
                function = source[source.index('cluster_host_lines() {'):]
                function = function[:function.index('\n}') + 2]
                function = function.replace('/etc/hosts', str(self.hosts_file))
                assignments = '\n'.join(line for line in source.splitlines()
                                        if line.startswith(('hosts=$(', 'scvms=', 'allhosts=$(')))
                program = function + '\n' + assignments + '\nprintf "%s\\n" "$hosts"\n'
                if kind == 'scvm':
                    program += 'printf "%s\\n" "$allhosts"\n'
                result = subprocess.run(['bash', '-c', program], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('#', result.stdout)
                self.assertNotIn('192.0.2.99', result.stdout)
                self.assertNotIn('203.0.113.', result.stdout)
                self.assertNotIn('192.0.2.21', result.stdout)
                if kind == 'scvm':
                    self.assertIn('198.51.100.12', result.stdout)
                else:
                    self.assertEqual(result.stdout.strip(), '192.0.2.11')


if __name__ == '__main__':
    unittest.main()
