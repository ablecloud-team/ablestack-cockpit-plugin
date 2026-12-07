"""Inspect and clear the unused Glue cluster left by a failed SCVM bootstrap."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


FSID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
CONFIG_DIR = Path('/etc/ceph')
DATA_DIR = Path('/var/lib/ceph')
EXPORTER_DIR = Path('/usr/share/ablestack/ablestack-wall/process-exporter')
BOOTSTRAP_CONFIGS = ('ceph.conf', 'ceph.conf_')
BOOTSTRAP_KEYS = ('ceph.client.admin.keyring', 'ceph.pub')


def config_fsids(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'{path}의 파일 형식을 확인해 주세요.')
    values = re.findall(r'^\s*fsid\s*=\s*([^\s#;]+)', path.read_text(), re.I | re.M)
    if any(not FSID.fullmatch(value.lower()) for value in values):
        raise ValueError(f'{path}의 FSID 형식을 확인해 주세요.')
    return {value.lower() for value in values}


def inspect_node(kind, properties_path):
    if CONFIG_DIR.is_symlink() or DATA_DIR.is_symlink():
        raise ValueError('Ceph 설정·데이터 디렉터리 경로를 확인해 주세요.')
    if kind == 'host':
        bootstrap = json.loads(Path(properties_path).read_text()).get('bootstrap', {})
        if str(bootstrap.get('scvm', 'false')).lower() == 'true':
            raise ValueError('이미 스토리지센터 구성 완료 상태가 저장되어 있습니다.')
    elif not any(path.is_file() and path.stat().st_size for path in
                 (EXPORTER_DIR / 'scvm_process.yml', EXPORTER_DIR / 'process.yml')):
        raise ValueError('process-exporter 설정 파일(scvm_process.yml, process.yml)이 없습니다.')

    paths = set(CONFIG_DIR.glob('*.conf'))
    paths.update(CONFIG_DIR / name for name in BOOTSTRAP_CONFIGS if (CONFIG_DIR / name).exists())
    configs = {path.name: sorted(config_fsids(path)) for path in paths}
    data_dirs = [path for path in DATA_DIR.glob('*') if FSID.fullmatch(path.name)]
    if any(path.is_symlink() or not path.is_dir() for path in data_dirs):
        raise ValueError('Ceph 클러스터 데이터 디렉터리를 확인해 주세요.')
    daemon_fsids = {path.name for path in data_dirs}
    cephadm = shutil.which('cephadm')
    if not cephadm and (daemon_fsids or kind == 'scvm'):
        raise ValueError('cephadm 명령을 찾을 수 없습니다.')
    daemons = json.loads(subprocess.check_output([cephadm, 'ls', '--no-detail'], timeout=15)) if cephadm else []
    for daemon in daemons:
        fsid = daemon.get('fsid') or ''
        if not FSID.fullmatch(fsid):
            raise ValueError('기존 Ceph 데몬의 FSID를 확인할 수 없습니다.')
        if daemon['name'].startswith('osd.'):
            raise ValueError('기존 OSD가 있어 자동으로 다시 구성할 수 없습니다.')
        daemon_fsids.add(fsid)
    return {'configs': configs, 'daemon_fsids': sorted(daemon_fsids),
            'has_monitor': any(daemon['name'].startswith('mon.') for daemon in daemons)}


def inventory_fsids(inventory):
    return set(inventory['daemon_fsids']).union(*inventory['configs'].values())


def clean_node(kind, properties_path, fsid):
    inventory = inspect_node(kind, properties_path)
    if not FSID.fullmatch(fsid) or inventory_fsids(inventory) - {fsid}:
        raise ValueError('확인한 FSID와 현재 Ceph 구성이 일치하지 않습니다.')
    configs = [CONFIG_DIR / name for name in BOOTSTRAP_CONFIGS if inventory['configs'].get(name) == [fsid]]
    if fsid in inventory['daemon_fsids']:
        subprocess.run(['cephadm', 'rm-cluster', '--force', '--fsid', fsid], check=True, timeout=100)
    if configs:
        # cephadm may already have removed these. Only remove files tied to this bootstrap.
        for path in configs:
            if path.exists() and config_fsids(path) != {fsid}:
                raise ValueError(f'{path}의 FSID가 변경되었습니다.')
        if inventory['configs'].get('ceph.conf') == [fsid]:
            for name in BOOTSTRAP_KEYS:
                (CONFIG_DIR / name).unlink(missing_ok=True)
        for path in configs:
            path.unlink(missing_ok=True)
    if fsid in inventory_fsids(inspect_node(kind, properties_path)):
        raise RuntimeError('지정한 FSID의 Ceph 구성 일부가 남아 있습니다.')


def node_operation(client, target, arguments, logfile=None):
    try:
        result = client.execute(target, ['python3', '-c', Path(__file__).read_text(), *arguments],
                                timeout=150 if arguments[0] == 'clean' else 25)
    except (OSError, RuntimeError) as error:
        raise RuntimeError(f'{target} · Cube Agent 요청에 실패했습니다. {error}') from None
    if logfile is not None:
        logfile.write(result.stdout)
        logfile.write(result.stderr)
        logfile.flush()
    if result.returncode:
        reason = result.stderr.decode('utf-8', 'replace').strip().splitlines()
        raise RuntimeError(f'{target} · {reason[-1][:350] if reason else "Ceph 상태를 확인하지 못했습니다."}')
    return result.stdout


def reconfigure_plan(client, profile, plugin_root):
    if profile['type'] not in ('ablestack-hci', 'ablestack-hci-filesystem'):
        raise ValueError('Glue 재구성은 HCI 스토리지센터에서만 실행할 수 있습니다.')
    rows = profile['hosts']
    targets = [(row['hostname'], 'host') for row in rows] + [(f"scvm{int(row['index'])}", 'scvm') for row in rows]
    if not targets or len({node for node, _ in targets}) != len(targets):
        raise ValueError('클러스터 프로파일의 호스트와 SCVM 목록을 확인해 주세요.')
    properties = str(plugin_root / 'tools/properties/ablestack.json')

    def inspect(target):
        node, kind = target
        return json.loads(node_operation(client, node, ['inspect', kind, properties]))

    with ThreadPoolExecutor(max_workers=8) as executor:
        inventory = list(executor.map(inspect, targets))
    fsids = set().union(*(inventory_fsids(value) for value in inventory))
    if len(fsids) > 1:
        raise ValueError('서로 다른 Glue FSID가 발견되었습니다. 삭제할 대상을 먼저 확인해 주세요.')
    fsid = next(iter(fsids), '')
    if any(name not in BOOTSTRAP_CONFIGS and fsid in values
           for node in inventory for name, values in node['configs'].items()):
        raise ValueError('기본 Glue 설정 외에 같은 FSID의 별도 설정 파일이 있어 자동 정리를 중단했습니다.')
    monitors = [node for (node, _), state in zip(targets, inventory) if state['has_monitor']]
    working_monitor = None
    if any(value['daemon_fsids'] for value in inventory):
        if not monitors:
            raise ValueError('Glue 모니터에서 OSD와 풀 상태를 확인할 수 없습니다.')
        for monitor in monitors:
            result = client.execute(monitor, ['ceph', 'osd', 'dump', '--format', 'json'], timeout=15)
            if result.returncode == 0:
                osdmap = json.loads(result.stdout)
                if osdmap.get('fsid') != fsid or osdmap['osds'] or any(
                    pool['pool_name'] != '.mgr' for pool in osdmap['pools']
                ):
                    raise ValueError('기존 OSD 또는 풀이 발견되었거나 FSID가 달라 자동으로 다시 구성할 수 없습니다.')
                working_monitor = monitor
                break
        else:
            raise ValueError('Glue 모니터에서 OSD와 풀 상태를 확인할 수 없습니다.')

    # Leave monitors until last so that a retry can still verify the cluster after earlier failures.
    targets.sort(key=lambda target: target[0] in monitors)
    return fsid, targets, properties, working_monitor


if __name__ == '__main__':
    try:
        action, role, properties_path, *args = sys.argv[1:]
        if action == 'inspect':
            print(json.dumps(inspect_node(role, properties_path)))
        elif action == 'clean':
            clean_node(role, properties_path, *args)
    except Exception as error:
        sys.exit(str(error))
