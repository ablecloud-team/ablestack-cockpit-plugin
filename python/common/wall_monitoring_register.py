"""Append a reviewed monitoring profile on the operating Wall CCVM."""
import fcntl
import glob
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

import yaml

if 'validate_profile' not in globals():
    from wall_monitoring_profile import profile_revision, validate_profile


PROMETHEUS = Path('/usr/share/ablestack/ablestack-wall/prometheus')
WALL = Path('/etc/ablestack/wall')
GLUE_JOB = 'wall-glue-federation'
GLUE_METRICS = 'ceph_health_status|ceph_cluster_total_bytes|ceph_cluster_total_used_raw_bytes|ceph_osd_up'
CUBE_JOBS = {'cube': 13003, 'libvirt': 13002, 'ipmi': 13006, 'host-license': 13007,
             'cube-process-exporter': 13004, 'cube-blackbox': None}
SCVM_JOBS = {'scvm': 13003, 'scvm-process-exporter': 13004, 'scvm-blackbox': None}


def target_groups(job, directory):
    groups = list(job.get('static_configs') or [])
    for discovery in job.get('file_sd_configs') or []:
        for pattern in discovery['files']:
            for file in glob.glob(str(directory / pattern)):
                groups.extend(yaml.safe_load(Path(file).read_text()) or [])
    return groups


def collected(labels, targets, groups):
    covered = set()
    for group in groups:
        matching = targets.intersection(group['targets'])
        if matching and not all(group.get('labels', {}).get(key) == value for key, value in labels.items()):
            raise ValueError('다른 수집 대상과 관리 IP가 중복됩니다. ' + ', '.join(sorted(matching)))
        covered.update(matching)
    return covered


def current_cluster_label(profile, jobs, directory):
    cube = {f'{ip}:13003' for ip in profile['cube']}
    groups = target_groups(jobs['cube'], directory)
    labels = {group.get('labels', {}).get('cluster', '') for group in groups if cube.intersection(group['targets'])}
    if len(labels) > 1 or '' in labels:
        raise ValueError('등록하려는 Cube가 이미 다른 수집 설정에 포함돼 있습니다.')
    label = next(iter(labels), profile['cluster_id'])
    if label != profile['cluster_id']:
        existing = {target for group in groups if group.get('labels', {}).get('cluster') == label
                    for target in group['targets']}
        if existing != cube:
            raise ValueError('등록하려는 Cube 중 일부가 다른 클러스터 수집 설정에 포함돼 있습니다.')
    return label


def discovered_file(job, path):
    entries = job.setdefault('file_sd_configs', [])
    if not any(str(path) in entry['files'] for entry in entries):
        entries.append({'files': [str(path)]})


def add_glue(profile, label, jobs, config, wall, directory):
    if not profile['scvm']:
        return {}
    job = jobs.get(GLUE_JOB)
    if job is None:
        job = {'job_name': GLUE_JOB, 'scrape_interval': '30s', 'metrics_path': '/federate',
               'honor_labels': True, 'params': {'match[]': [f'{{__name__=~"{GLUE_METRICS}"}}']}}
        config['scrape_configs'].append(job)
    ips = {f'{ip}:9095' for ip in profile['scvm']}
    labels = {'wall_cluster_id': label, 'wall_cluster_name': profile['name']}
    matching = [group for group in target_groups(job, directory)
                if ips.intersection(group['targets'])]
    if any(group.get('labels', {}).get('wall_cluster_id') != label for group in matching):
        raise ValueError('다른 Glue 클러스터에 같은 SCVM 관리 IP가 등록돼 있습니다.')
    existing_names = {group.get('labels', {}).get('wall_cluster_name') for group in matching}
    if len(existing_names) == 1:
        labels['wall_cluster_name'] = existing_names.pop()
    for group in target_groups(job, directory):
        other = group.get('labels', {})
        if other.get('wall_cluster_name') == labels['wall_cluster_name'] and other.get('wall_cluster_id') != label:
            raise ValueError('같은 이름의 클러스터가 이미 등록되어 있습니다.')
    path = wall / 'targets.d' / profile['cluster_id'] / 'glue.json'
    missing = ips - collected({'wall_cluster_id': label}, ips, matching)
    if missing:
        discovered_file(job, path)
        if path.exists():
            missing.update(json.loads(path.read_text())[0]['targets'])
        return {path: [{'targets': sorted(missing), 'labels': labels}]}
    return {}


def deployment_plan(profile, config, directory, wall):
    jobs = {job['job_name']: job for job in config['scrape_configs']}
    if 'cube' not in jobs:
        raise ValueError('Wall의 Cube 수집 작업을 확인해 주세요.')
    label = current_cluster_label(profile, jobs, directory)
    new_label = label == profile['cluster_id']
    device_jobs = [(CUBE_JOBS, profile['cube']), (SCVM_JOBS, profile['scvm'])]
    targets = {}
    for options, hosts in device_jobs:
        if not hosts:
            continue
        for name, port in options.items():
            if name not in jobs:
                if name == 'scvm':
                    jobs[name] = {'job_name': name}
                    config['scrape_configs'].append(jobs[name])
                else:
                    continue
            targets[name] = {f'{host}:{port}' if port else host for host in hosts}
    if 'blackbox-tcp' in jobs:
        targets['blackbox-tcp'] = {f'{ip}:{port}' for ip in profile['cube']
                                   for port in (13002, 13003, 13004, 13006, 19090)}
        targets['blackbox-tcp'].update(f'{ip}:{port}' for ip in profile['scvm'] for port in (13003, 13004))
    files = {}
    for name, expected in targets.items():
        job = jobs[name]
        required_labels = {'cluster': label}
        known = collected(required_labels, expected, target_groups(job, directory))
        if known == expected:
            continue
        path = wall / 'targets.d' / profile['cluster_id'] / f'{name}.json'
        discovered_file(job, path)
        if name == 'cube' and new_label:
            required_labels.update(wall_cluster_name=profile['name'], wall_cluster_product=profile['type'])
        per_profile = (expected - known)
        if path.exists():
            per_profile.update(json.loads(path.read_text())[0]['targets'])
        files[path] = [{'targets': sorted(per_profile), 'labels': required_labels}]
    files.update(add_glue(profile, label, jobs, config, wall, directory))
    return label, files


def atomic_write(path, content, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            os.fchmod(stream.fileno(), mode if mode is not None else 0o644)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def prometheus_data(path):
    opener = build_opener(ProxyHandler({}))
    with opener.open('http://127.0.0.1:13001/api/v1/' + path, timeout=5) as response:
        return json.load(response)['data']


def reload_prometheus():
    previous = prometheus_data('status/runtimeinfo')['lastConfigTime']
    subprocess.run(['systemctl', 'kill', '--kill-who=main', '-s', 'HUP', 'prometheus'], check=True, timeout=10)
    for _ in range(20):
        time.sleep(.5)
        state = prometheus_data('status/runtimeinfo')
        if state['lastConfigTime'] != previous and state['reloadConfigSuccess']:
            return
    raise RuntimeError('Prometheus가 변경된 수집 설정을 불러오지 못했습니다.')


def check_targets(profile, label):
    exporters = {(kind, f'{ip}:13003') for kind in ('cube', 'scvm') for ip in profile[kind]}
    glue_ips = {f'{ip}:9095' for ip in profile['scvm']}
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        active = prometheus_data('targets?state=active')['activeTargets']
        healthy = {(item['scrapePool'], item['discoveredLabels'].get('__address__'))
                   for item in active if item['health'] == 'up' and item['labels'].get('cluster') == label}
        glue_ready = not glue_ips or any(
            item['scrapePool'] == GLUE_JOB and item['health'] == 'up' and
            item['labels'].get('wall_cluster_id') == label and item['discoveredLabels'].get('__address__') in glue_ips
            for item in active)
        if exporters.issubset(healthy) and glue_ready:
            return
        time.sleep(2)
    unavailable = [address for _, address in sorted(exporters - healthy)]
    if not glue_ready:
        unavailable.append('Glue 지표 (' + ', '.join(sorted(glue_ips)) + ')')
    raise RuntimeError('Wall에서 수집을 확인하지 못했습니다. ' + ', '.join(unavailable))


def register(profile, directory=PROMETHEUS, wall=WALL):
    profile = validate_profile(profile)
    wall.mkdir(parents=True, exist_ok=True)
    with (wall / '.register.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config_path = directory / 'prometheus.yml'
        initial = config_path.read_bytes()
        config = yaml.safe_load(initial)
        label, files = deployment_plan(profile, config, directory, wall)
        originals = {path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode)) if path.exists() else None
                     for path in files}
        config_written = False
        mode = stat.S_IMODE(config_path.stat().st_mode)
        try:
            if files:
                for path, contents in files.items():
                    atomic_write(path, (json.dumps(contents, ensure_ascii=False, indent=2) + '\n').encode())
                data = yaml.safe_dump(config, sort_keys=False).encode()
                with tempfile.NamedTemporaryFile(dir=directory, suffix='.yml') as draft:
                    draft.write(data)
                    draft.flush()
                    subprocess.run([str(directory / 'promtool'), 'check', 'config', draft.name],
                                   cwd=directory, check=True, stdout=subprocess.DEVNULL, timeout=15)
                if config_path.read_bytes() != initial:
                    raise RuntimeError('Wall 수집 설정이 변경되었습니다. 등록을 다시 시도해 주세요.')
                if config != yaml.safe_load(initial):
                    atomic_write(config_path, data, mode)
                    config_written = True
                    reload_prometheus()
            check_targets(profile, label)
        except Exception:
            for path, original in originals.items():
                if original:
                    atomic_write(path, *original)
                else:
                    path.unlink(missing_ok=True)
            if config_written and config_path.read_bytes() == data:
                atomic_write(config_path, initial, mode)
                reload_prometheus()
            raise
    return {'version': 1, 'wall': profile['wall'], 'revision': profile_revision(profile)}


if __name__ == '__main__':
    try:
        print(json.dumps({'code': 200, 'val': register(json.load(sys.stdin))}))
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError, URLError, yaml.YAMLError) as error:
        print(json.dumps({'code': 500, 'message': str(error)}, ensure_ascii=False))
