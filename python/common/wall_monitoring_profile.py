"""Monitoring targets exchanged by the two Cockpit administrators."""
from hashlib import sha256
from ipaddress import IPv4Address
import json
import re
from urllib.parse import urlsplit


SHARED_PRODUCTS = ('ablestack-hci', 'ablestack-vm')


def management_ip(value):
    try:
        address = IPv4Address(value) if isinstance(value, str) else None
    except ValueError:
        address = None
    if (address is None or address.is_loopback or address.is_link_local or
            address.is_multicast or address.is_reserved or address.is_unspecified):
        raise ValueError('수집 대상의 IPv4 관리 주소를 확인해 주세요.')
    return str(address)


def wall_address(value):
    try:
        url = urlsplit(value)
        if url.scheme == 'https' and url.hostname and not (
                url.username is not None or url.password is not None or url.query or url.fragment or
                any(c.isspace() or ord(c) < 32 or c == '\\' for c in value)):
            host = url.hostname
            return f'https://[{host}]:18081' if ':' in host else f'https://{host}:18081'
    except (AttributeError, TypeError, ValueError):
        pass
    raise ValueError('기존 모니터링센터의 HTTPS 주소를 확인해 주세요.')


def monitoring_name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or any(ord(c) < 32 for c in value):
        raise ValueError('클러스터 표시 이름은 1~80자로 입력해 주세요.')
    return value.strip()


def target_addresses(cluster):
    kind = cluster.get('type')
    hosts = cluster.get('hosts') or []
    if kind not in SHARED_PRODUCTS or not isinstance(hosts, list) or not 1 <= len(hosts) <= 99:
        raise ValueError('클러스터 유형과 구성 호스트를 확인해 주세요.')
    return {
        'cube': [row['ablecube'] for row in hosts],
        'scvm': [row['scvmMngt'] for row in hosts] if kind == 'ablestack-hci' else [],
    }


def validate_profile(profile):
    if (not isinstance(profile, dict) or type(profile.get('version')) is not int or profile['version'] != 1 or
            profile.get('type') not in SHARED_PRODUCTS):
        raise ValueError('지원하는 Wall 수집 대상 프로필을 선택해 주세요.')
    cluster_id = profile.get('cluster_id')
    if not isinstance(cluster_id, str) or not re.fullmatch(r'[0-9a-f]{64}', cluster_id):
        raise ValueError('수집 대상 프로필의 클러스터 식별자를 확인해 주세요.')
    cube, scvm = profile.get('cube'), profile.get('scvm')
    hci = profile['type'] == 'ablestack-hci'
    if (not isinstance(cube, list) or not isinstance(scvm, list) or
            not (3 if hci else 1) <= len(cube) <= 99 or len(scvm) != (len(cube) if hci else 0)):
        raise ValueError('수집 대상 프로필의 Cube와 SCVM 수를 확인해 주세요.')
    addresses = [management_ip(ip) for ip in cube + scvm]
    if len(set(addresses)) != len(addresses):
        raise ValueError('수집 대상의 관리 IP가 중복됩니다.')
    wall = wall_address(profile.get('wall'))
    if wall != profile['wall']:
        raise ValueError('수집 대상 프로필의 Wall 주소를 확인해 주세요.')
    return {'version': 1, 'type': profile['type'], 'cluster_id': cluster_id, 'wall': wall,
            'name': monitoring_name(profile.get('name')),
            'cube': sorted(addresses[:len(cube)]), 'scvm': sorted(addresses[len(cube):])}


def profile_revision(profile):
    keys = ('type', 'cluster_id', 'wall', 'cube', 'scvm')
    return sha256(json.dumps({key: profile[key] for key in keys}, sort_keys=True).encode()).hexdigest()
