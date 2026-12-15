#!/usr/bin/env python3
"""Run center configuration with a jumbo-frame gate and public, streamed progress messages."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from jumbo_precheck import PREFIX, failure_guidance, probe_timeout, progress, storage_targets
from scvm_reconfigure import FSID, node_operation, reconfigure_plan


CCVM_RECORD_ID = '''
from pathlib import Path
config = Path('/etc/ablestack')
identifier = config / 'ccvm-deployment-id'
identity = (identifier if identifier.is_file() else Path('/etc/machine-id')).read_text().strip()
if not identity:
    raise ValueError('CCVM 설치 식별자가 비어 있습니다.')
config.mkdir(parents=True, exist_ok=True)
(config / 'ccvm-configured-id').write_text(identity + '\\n')
print(identity)
'''


class ProgressStream:
    """Keep command output in the administrator log and forward only explicit progress lines."""
    def __init__(self, logfile):
        self.logfile = logfile
        self.pending = b''

    def write(self, data):
        self.logfile.write(data)
        self.pending += data
        while b'\n' in self.pending:
            line, self.pending = self.pending.split(b'\n', 1)
            self.forward(line)
        if len(self.pending) > 65536:
            self.pending = b''

    def forward(self, line):
        if line.startswith(PREFIX.encode()):
            print(line.decode('utf-8', 'replace'), flush=True)

    def flush(self):
        self.logfile.flush()

    def finish(self):
        self.forward(self.pending)
        self.pending = b''
        self.flush()


def execute_logged(client, target, argv, logfile, **options):
    output, errors = ProgressStream(logfile), ProgressStream(logfile)
    try:
        result = client.execute(target, argv, stdout=output, stderr=errors, **options)
    finally:
        output.finish()
        errors.finish()
    return result.returncode


def read_cluster_profile(plugin_root):
    return json.loads((plugin_root / 'tools/properties/cluster.json').read_text())['clusterConfig']


def configure_center(kind, license_type, client, plugin_root, logfile, hosts_file=Path('/etc/hosts'),
                     reconfigure_fsid=None):
    profile = read_cluster_profile(plugin_root)
    hosts = [host['hostname'] for host in profile['hosts']]
    if not hosts:
        raise ValueError('클러스터 프로파일에 호스트가 없습니다.')
    title = '스토리지센터' if kind == 'scvm' else '클라우드센터'
    if kind == 'scvm':
        contents = hosts_file.read_text()
        targets = storage_targets(contents)
        progress('스토리지 네트워크 통신을 확인합니다.')
        # The contextual "scvm" alias selects only this host's SCVM. All pings run there.
        probe = (Path(__file__).with_name('jumbo_precheck.py')).read_text()
        try:
            code = execute_logged(client, 'scvm', ['python3', '-u', '-c', probe], logfile,
                                  stdin=contents.encode(), timeout=probe_timeout(len(targets)))
        except Exception:
            failure_guidance()
            raise
        if code:
            failure_guidance()
            raise RuntimeError('점보 프레임 통신 검사에 실패했습니다. 스토리지센터 구성은 실행하지 않았습니다.')

    if reconfigure_fsid is not None:
        progress('전체 호스트와 SCVM의 Glue 재구성 대상을 확인합니다.')
        fsid, targets, properties, monitor = reconfigure_plan(client, profile, plugin_root)
        if fsid != reconfigure_fsid:
            raise ValueError('Glue FSID가 확인 시점과 다릅니다. 다시 구성에서 삭제 대상을 다시 확인해 주세요.')
        if fsid:
            if monitor and execute_logged(client, monitor, ['ceph', 'mgr', 'module', 'disable', 'cephadm'],
                                          logfile, timeout=30):
                raise RuntimeError('정리 중 Glue 데몬의 자동 재배치를 중지하지 못했습니다.')
            for target, role in targets:
                progress(f'{target}의 이전 Glue 클러스터 구성을 정리합니다.')
                node_operation(client, target, ['clean', role, properties, fsid], logfile)

    script = 'ccvm_bootstrap.sh' if kind == 'ccvm' else (
        'scvm_pf_bootstrap.sh' if profile['type'] == 'powerflex' else 'scvm_bootstrap.sh')
    progress(title + ' 구성 스크립트를 준비합니다.')
    # Refresh the seeded script so already-deployed VMs also emit the current progress messages.
    client.upload(kind, plugin_root / 'shell/host' / script, '/root/bootstrap.sh')
    progress(title + ' 구성 작업을 시작합니다.')
    # Keep the lock in flock's parent process, out of daemon/service descendants.
    command = ['flock', '-n', '-E', '75', '-o', '/run/lock/ablestack-' + kind + '-bootstrap.lock',
               '/bin/bash', '/root/bootstrap.sh']
    if kind == 'ccvm':
        command.append(license_type)
    code = execute_logged(client, kind, command, logfile, timeout=3600)
    if code == 75:
        raise RuntimeError('다른 작업에서 이미 ' + title + '를 구성하고 있습니다.')
    if code:
        raise RuntimeError(title + ' 구성 스크립트가 실패했습니다. 마지막 진행 단계를 확인하십시오. (종료 코드 ' + str(code) + ')')

    identity = ''
    if kind == 'ccvm' or profile['type'] in ('ablestack-hci', 'ablestack-hci-filesystem'):
        probe = ['python3', '-c', CCVM_RECORD_ID] if kind == 'ccvm' else ['ceph', 'fsid']
        try:
            result = client.execute(kind, probe, timeout=15)
            value = result.stdout.decode().strip()
            if result.returncode == 0 and (kind == 'ccvm' or FSID.fullmatch(value)):
                identity = value
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass
        if not identity:
            progress(title + ' 설치 식별자를 조회하지 못했습니다. 구성 완료 상태를 저장합니다.')
    progress('각 호스트에 ' + title + ' 구성 완료 상태를 저장합니다.')
    failures = []
    for host in hosts:
        try:
            result = client.execute(host, ['python3', str(plugin_root / 'python/common/center_progress.py'),
                                          kind + '-complete', identity], timeout=30)
            logfile.write(result.stdout)
            logfile.write(result.stderr)
            logfile.flush()
            if result.returncode or json.loads(result.stdout).get('code') != 200:
                failures.append(host)
        except (OSError, RuntimeError, ValueError):
            failures.append(host)
    if failures:
        raise RuntimeError(title + ' 구성은 완료됐지만 일부 호스트에 완료 상태를 저장하지 못했습니다. ' + ', '.join(failures))
    progress(title + ' 구성이 완료되었습니다.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('scvm', 'ccvm'))
    parser.add_argument('license_type', nargs='?', default='ablestack')
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument('--check-reconfigure', action='store_true')
    recovery.add_argument('--reconfigure-fsid')
    args = parser.parse_args()
    if args.kind != 'scvm' and (args.check_reconfigure or args.reconfigure_fsid is not None):
        parser.error('Glue 재구성은 스토리지센터에서만 실행할 수 있습니다.')
    if os.geteuid() != 0:
        raise PermissionError('Cockpit 관리자 접근이 필요합니다.')
    sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
    from client import Client
    root = Path(__file__).resolve().parents[2]
    if args.check_reconfigure:
        fsid, targets, _, _ = reconfigure_plan(Client(), read_cluster_profile(root), root)
        print(json.dumps({'fsid': fsid, 'targets': [node for node, _ in targets]}))
        return 0
    log_path = Path('/var/log') / (args.kind + '_bootstrap.log')
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, 'ab') as logfile:
        try:
            configure_center(args.kind, args.license_type, Client(), root, logfile,
                             reconfigure_fsid=args.reconfigure_fsid)
        except Exception as error:
            progress('구성 실패: ' + str(error))
            progress('상세 실행 로그: ' + str(log_path))
            return 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
