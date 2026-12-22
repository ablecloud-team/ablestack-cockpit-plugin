"""Cockpit operations for registering a cluster with an existing Wall."""
import json
from pathlib import Path
import socket
import sys
from urllib.parse import urlsplit

from cloud_center import cloud_center

COMMON = Path(__file__).resolve().parents[1] / 'common'
sys.path.insert(0, str(COMMON))
from wall_monitoring_profile import (management_ip, profile_revision, target_addresses,
                                     validate_profile, wall_address)


def shared_wall_configured(cluster, settings, center):
    saved = settings.get('monitoring', {}).get('shared_wall')
    if not center['registered'] or not isinstance(saved, dict):
        return False
    try:
        current = validate_profile(dict(saved, **target_addresses(cluster), wall=wall_address(center['url'])))
        return saved.get('revision') == profile_revision(current)
    except (KeyError, TypeError, ValueError):
        return False


def management_profile(adapter, cluster, center, name=None):
    from provision import fingerprint

    if center['mode'] != 'external' or not center['registered']:
        raise ValueError('기존 Mold에 클러스터 등록을 먼저 완료해 주세요.')
    ca = adapter.read_json('/etc/ablestack/node-agent/agent.json').get('tls', {}).get('ca')
    if not ca:
        raise ValueError('이 클러스터의 호스트 통신 등록을 완료해 주세요.')
    try:
        return validate_profile({
            'version': 1,
            'type': cluster.get('type'),
            'cluster_id': fingerprint(ca),
            'wall': wall_address(center['url']),
            'name': name or cluster['hosts'][0]['hostname'],
            **target_addresses(cluster),
        })
    except (KeyError, IndexError, OSError) as error:
        raise ValueError('cluster.json의 관리 IP와 호스트 통신 등록을 확인해 주세요.') from error


def bound_to_owner(wall, ccvm_ip):
    host = urlsplit(wall).hostname
    if host == ccvm_ip:
        return True
    try:
        addresses = socket.getaddrinfo(host, 18081, family=socket.AF_INET, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    return {item[4][0] for item in addresses} == {ccvm_ip}


def shared_registration(adapter, body):
    from workflows import update_center_progress

    cluster = adapter.cluster()
    settings = adapter.props()
    center = cloud_center(settings, cluster.get('type'))
    action = body.get('action')
    if action == 'list-profile':
        return {'code': 200, 'val': management_profile(adapter, cluster, center, body.get('name'))}
    if action == 'confirm':
        profile = management_profile(adapter, cluster, center)
        receipt = body.get('receipt')
        revision = profile_revision(profile)
        if (not isinstance(receipt, dict) or receipt.get('wall') != profile['wall'] or
                receipt.get('revision') != revision or receipt.get('version') != 1):
            raise ValueError('현재 클러스터와 기존 Wall 주소에 맞는 등록 확인서를 선택해 주세요.')
        completion = dict(profile, revision=revision, mold_url=center['url'])
        update_center_progress(adapter, 'shared-wall-complete', json.dumps(completion), local_last=True)
        return {'code': 200, 'val': {'wall': profile['wall']}}
    if action != 'register':
        raise ValueError('지원하지 않는 공유 모니터링 구성 작업입니다.')

    if center['mode'] != 'local' or str(settings.get('monitoring', {}).get('wall')).lower() != 'true':
        raise ValueError('기존 Wall 운영 클러스터에서 모니터링센터 구성을 완료해 주세요.')
    profile = validate_profile(body.get('profile'))
    ccvm_ip = management_ip(cluster.get('ccvm', {}).get('ip'))
    if not bound_to_owner(profile['wall'], ccvm_ip):
        raise ValueError('이 수집 대상 프로필의 Wall 주소가 이 클러스터의 CCVM 관리 IP와 다릅니다.')
    local = {ccvm_ip}
    for host in cluster.get('hosts', []):
        local.update(host[key] for key in ('ablecube', 'scvmMngt') if host.get(key))
    if local.intersection(profile['cube'] + profile['scvm']):
        raise ValueError('기존 Wall 운영 클러스터의 관리 IP가 수집 대상에 포함돼 있습니다.')

    # Only the locally installed program is run on the enrolled CCVM.
    program = (COMMON / 'wall_monitoring_profile.py').read_text() + '\n' + (COMMON / 'wall_monitoring_register.py').read_text()
    result = adapter.command(['python3', '-c', program], target='ccvm-mngt', timeout=160,
                             stdin=json.dumps(profile).encode())
    return adapter.success(adapter.parse_output(result))
