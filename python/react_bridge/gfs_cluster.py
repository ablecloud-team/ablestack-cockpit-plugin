"""Start ABLESTACK-VM's PCS cluster and verify fencing before shared storage creation."""

import ipaddress
import time
import xml.etree.ElementTree as ET
from subprocess import TimeoutExpired

from operations import atom, checked
from progress import emit

CLUSTER = 'cloudcenter_cluster'
LOCKING = (
    ('glue-dlm', 'ocf:pacemaker:controld'),
    ('glue-lvmlockd', 'ocf:heartbeat:lvmlockd'),
)
COMMAND_FAILURE = (OSError, RuntimeError, TimeoutError, TimeoutExpired)
STATUS_FAILURE = (*COMMAND_FAILURE, ET.ParseError)


def nodes_for(profile):
    configured = {str(value) for value in profile.get('pcsCluster', {}).values() if value}
    nodes = {}
    for row in profile.get('hosts', []):
        name = atom(row['hostname'])
        addresses = configured.intersection((name, row.get('ablecube'), row.get('ablecubePn')))
        if name in nodes or (configured and len(addresses) != 1):
            raise ValueError(f'{name} 호스트의 PCS 주소를 확인해 주세요.')
        nodes[name] = atom(next(iter(addresses), name))
    if not nodes or (configured and configured != set(nodes.values())) or len(set(nodes.values())) != len(nodes):
        raise ValueError('cluster.json의 PCS 노드 목록을 확인해 주세요.')
    return nodes


def status(a):
    try:
        return ET.fromstring(a.command(['pcs', 'status', 'xml'], timeout=10, record=False))
    except STATUS_FAILURE:
        return None


def online_nodes(root, nodes):
    rows = {node.get('name'): node for node in root.findall('./nodes/node')}
    return {name: next((candidate for candidate in (address, name)
                        if candidate in rows and rows[candidate].get('online') == 'true'
                        and rows[candidate].get('standby', 'false') == 'false'
                        and rows[candidate].get('maintenance', 'false') == 'false'
                        and rows[candidate].get('unclean', 'false') == 'false'), None)
            for name, address in nodes.items()}


def current_nodes(root, nodes):
    dc = root.find('./summary/current_dc')
    if dc is None or dc.get('present') != 'true' or dc.get('with_quorum') != 'true':
        return None
    members = {node.get('name') for node in root.findall('./nodes/node')}
    expected = set(nodes) | set(nodes.values())
    if not members <= expected or len(members) > len(nodes):
        raise RuntimeError('Pacemaker 구성의 노드 목록이 cluster.json과 일치하지 않습니다.')
    online = online_nodes(root, nodes)
    return online if all(online.values()) else None


def wait_for_cluster(a, nodes, seconds=75):
    """A successful pcs start can precede DC election and node membership."""
    deadline = time.monotonic() + seconds
    while True:
        root = status(a)
        names = current_nodes(root, nodes) if root is not None else None
        if names:
            return root, names
        if time.monotonic() >= deadline:
            offline = ', '.join(name for name, member in online_nodes(root, nodes).items() if member is None) if root is not None else ''
            if offline:
                raise RuntimeError(f'{offline} 호스트의 Pacemaker 온라인 상태를 확인할 수 없습니다.')
            raise RuntimeError('Pacemaker 클러스터의 정상 기동과 쿼럼을 확인할 수 없습니다.')
        time.sleep(3)


def run_checked(a, argv, message, **kwargs):
    try:
        return a.command(argv, **kwargs)
    except COMMAND_FAILURE:
        # Some commands echo their arguments on error, including passwords.
        raise RuntimeError(message) from None


def prepare(a, nodes):
    if status(a) is None:
        try:
            a.command(['pcs', 'cluster', 'config'], timeout=10, record=False)
            existing = True
        except COMMAND_FAILURE:
            existing = False
        if existing:
            run_checked(a, ['pcs', 'cluster', 'start', '--all'],
                        '기존 Pacemaker 클러스터를 시작하지 못했습니다.', timeout=90)
        else:
            for name in nodes:
                run_checked(a, ['systemctl', 'enable', '--now', 'pcsd.service'],
                            f'{name} 호스트에서 pcsd를 시작하지 못했습니다.', target=name, timeout=30)
                run_checked(a, ['chpasswd'], f'{name} 호스트의 PCS 계정을 설정하지 못했습니다.',
                            target=name, stdin=b'hacluster:password\n', timeout=20, record=False)
            for name, addr in nodes.items():
                run_checked(a, ['pcs', 'host', 'auth', addr, '-u', 'hacluster', '-p', 'password'],
                            f'{name} 호스트의 PCS 인증에 실패했습니다.', timeout=30, record=False)
            quorum = ['quorum', 'wait_for_all=1', 'last_man_standing=1'] if len(nodes) > 1 else []
            run_checked(a, ['pcs', 'cluster', 'setup', CLUSTER, '--start', *nodes.values(), *quorum],
                        'Pacemaker 클러스터를 생성하거나 시작하지 못했습니다.', timeout=120)
    wait_for_cluster(a, nodes)
    run_checked(a, ['pcs', 'cluster', 'enable', '--all'],
                '부팅 시 Pacemaker 자동 시작을 등록하지 못했습니다.', timeout=60)
    return {'code': 200}


def fence_inputs(nodes, devices):
    by_host = {}
    endpoints = set()
    for device in devices:
        name = device.get('hostname')
        if name not in nodes or name in by_host:
            raise ValueError('펜싱 장치에 지정된 호스트가 중복되었거나 클러스터 구성과 일치하지 않습니다.')
        try:
            ip = str(ipaddress.IPv4Address(device.get('ipaddr', '')))
            port = int(device.get('ipport') or 623)
            if not 1 <= port <= 65535:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError(f'{name} 호스트의 IPMI 주소 또는 포트를 확인해 주세요.') from None
        if (ip, port) in endpoints:
            raise ValueError(f'{name} 호스트의 IPMI 주소 및 포트가 다른 호스트와 중복됩니다.')
        login = device.get('login')
        password = device.get('passwd')
        if not isinstance(login, str) or not login or not isinstance(password, str) or not password:
            raise ValueError(f'{name} 호스트의 IPMI 계정 정보를 확인해 주세요.')
        endpoints.add((ip, port))
        by_host[name] = (ip, str(port), login, password)
    if nodes.keys() != by_host.keys():
        missing = ', '.join(name for name in nodes if name not in by_host)
        raise ValueError(f'{missing} 호스트의 펜싱 장치 정보가 필요합니다.')
    return by_host


def cib(a):
    output = run_checked(a, ['cibadmin', '--query', '--scope', 'configuration'],
                         'Pacemaker 리소스 설정을 조회하지 못했습니다.', timeout=15, record=False)
    try:
        return ET.fromstring(output)
    except ET.ParseError:
        raise RuntimeError('Pacemaker 리소스 설정을 읽지 못했습니다.') from None


def attributes(resource):
    return {pair.get('name'): pair.get('value') for pair in resource.findall('./instance_attributes/nvpair')}


def resource_started(resource, eligible):
    return (resource is not None and resource.get('role') == 'Started'
            and resource.get('managed', 'true') == 'true'
            and resource.get('active', 'true') == 'true'
            and all(resource.get(flag, 'false') == 'false' for flag in ('failed', 'blocked', 'orphaned'))
            and any(node.get('name') in eligible for node in resource.findall('./node')))


def verify_ipmi(a, name, peer, ip, port, login, password):
    try:
        a.command(['fence_ipmilan', '--ip=' + ip, '--ipport=' + port, '--username=' + login,
                   '--password=' + password, '--lanplus', '--action=status'],
                  target=peer, timeout=30, record=False)
    except COMMAND_FAILURE as error:
        detail = str(error).lower()
        if any(word in detail for word in ('unauthorized', 'invalid user', 'authentication', 'rakp', 'password invalid')):
            reason = 'IPMI 인증에 실패했습니다.'
        elif 'timed out' in detail or 'timeout' in detail:
            reason = 'IPMI 응답 대기 시간이 초과되었습니다.'
        else:
            reason = 'IPMI 전원 상태를 조회하지 못했습니다.'
        raise RuntimeError(f'{name} 호스트의 {reason} {peer}에서 {ip} 연결과 IPMI 계정 정보를 확인해 주세요.') from None


def verify_fences(root, names, config):
    options = root.find('./summary/cluster_options')
    if options is None or options.get('stonith-enabled') != 'true':
        return {name: 'Pacemaker 펜싱이 비활성화되어 있습니다.' for name in names}
    configured = {item.get('id'): item for item in config.findall('./resources//primitive')}
    resources = {item.get('id'): item for item in root.findall('./resources//resource')}
    failures = {}
    for name, node in names.items():
        identifier = 'fence-' + name
        resource = configured.get(identifier)
        state = resources.get(identifier)
        eligible = set(names.values()) - {node} if len(names) > 1 else {node}
        if resource is None or resource.get('class') != 'stonith' or resource.get('type') != 'fence_ipmilan':
            failures[name] = 'IPMI 펜싱 장치가 등록되지 않았습니다.'
        elif attributes(resource).get('pcmk_host_list') != node:
            failures[name] = '펜싱 장치의 대상 노드가 일치하지 않습니다.'
        elif state is not None and state.get('failed') == 'true':
            failures[name] = 'Pacemaker에서 펜싱 리소스 실패를 보고했습니다.'
        elif not resource_started(state, eligible):
            failures[name] = '펜싱 리소스가 실행 가능한 노드에서 시작되지 않았습니다.'
    return failures


def configure_fencing(a, nodes, devices, prepare_lvm=None):
    devices = fence_inputs(nodes, devices)
    _, names = wait_for_cluster(a, nodes)
    config = cib(a)
    resources = {item.get('id'): item for item in config.findall('./resources//primitive')}
    if prepare_lvm is not None:
        # Validate every BMC before enabling fencing in a running HCI cluster.
        for name in names:
            emit(a, f'{name} 호스트의 IPMI 전원 상태를 조회합니다.')
            for peer in (other for other in nodes if other != name):
                verify_ipmi(a, name, peer, *devices[name])
    for name, node in names.items():
        ip, port, login, password = devices[name]
        peer = next((other for other in nodes if other != name), name)
        if prepare_lvm is None:
            emit(a, f'{name} 호스트의 IPMI 전원 상태를 조회합니다.')
            verify_ipmi(a, name, peer, ip, port, login, password)

        fence = 'fence-' + name
        values = {'ip': ip, 'ipport': port, 'username': login, 'password': password, 'lanplus': '1',
                  'method': 'onoff', 'delay': '10', 'pcmk_host_list': node}
        if prepare_lvm is None:
            values.update(pcmk_off_action='off', pcmk_reboot_action='off')
        fields = [f'{key}={value}' for key, value in values.items()]
        resource = resources.get(fence)
        if resource is None:
            run_checked(a, ['pcs', 'stonith', 'create', fence, 'fence_ipmilan', *fields],
                        f'{name} 호스트의 펜싱 리소스 등록에 실패했습니다.', timeout=30, record=False)
        else:
            if resource.get('class') != 'stonith' or resource.get('type') != 'fence_ipmilan':
                raise RuntimeError(f'{name} 호스트의 펜싱 리소스 이름이 다른 리소스와 충돌합니다.')
            if any(attributes(resource).get(key) != value for key, value in values.items()):
                run_checked(a, ['pcs', 'stonith', 'update', fence, *fields],
                            f'{name} 호스트의 펜싱 리소스 갱신에 실패했습니다.', timeout=30, record=False)
        if len(names) > 1 and not any(item.get('rsc') == fence and item.get('node') == node
                                     and item.get('score') == '-INFINITY'
                                     for item in config.findall('./constraints/rsc_location')):
            run_checked(a, ['pcs', 'constraint', 'location', 'add', fence + '-avoid-self', fence, node, '-INFINITY'],
                        f'{name} 호스트의 펜싱 실행 노드 제약을 설정하지 못했습니다.', timeout=30)

    policy = ['stonith-enabled=true']
    if prepare_lvm is None:
        policy.append('stonith-action=off')
    policy.append('no-quorum-policy=freeze')
    run_checked(a, ['pcs', 'property', 'set', *policy],
                'Pacemaker 펜싱 및 GFS2 쿼럼 정책을 적용하지 못했습니다.', timeout=30)
    config = cib(a)
    wait_for_storage(a, nodes, config)
    if prepare_lvm is None:
        checked(a, 'gfs/gfs_manage.py', ['--modify-lvm-conf', '--list-ip', ' '.join(nodes)])
    else:
        prepare_lvm()
    ensure_locking(a, config)
    return {'code': 200}


def ensure_locking(a, config):
    locking = config.find("./resources/clone[@id='glue-locking-clone']")
    group = config.find(".//group[@id='glue-locking']")
    existing = {item.get('id') for item in group.findall('./primitive')} if group is not None else set()
    for rid, agent in LOCKING:
        if rid not in existing:
            run_checked(a, ['pcs', 'resource', 'create', rid, agent, '--group', 'glue-locking',
                            'op', 'monitor', 'interval=45s', 'on-fail=fence'],
                        f'공유 스토리지 잠금 리소스 {rid}를 생성하지 못했습니다.', timeout=30)
    if locking is None:
        run_checked(a, ['pcs', 'resource', 'clone', 'glue-locking', 'interleave=true'],
                    '공유 스토리지 잠금 복제 리소스를 생성하지 못했습니다.', timeout=30)


def wait_for_storage(a, nodes, config, *, check_locking=False, seconds=75):
    deadline = time.monotonic() + seconds
    while True:
        root = status(a)
        names = current_nodes(root, nodes) if root is not None else None
        failures = verify_fences(root, names, config) if names else {}
        if names and not failures and not check_locking:
            return
        if names and not failures:
            resources = root.findall('./resources//resource')
            locking = [name for name, node in names.items()
                       if any(not any(item.get('id', '').split(':')[0] == rid and resource_started(item, {node})
                                      for item in resources) for rid, _ in LOCKING)]
            if not locking:
                return
        if time.monotonic() >= deadline:
            if not names:
                raise RuntimeError('Pacemaker 온라인 상태를 확인할 수 없어 GFS2 구성을 중단했습니다.')
            if failures:
                raise RuntimeError(' '.join(f'{name} 호스트 · {reason}' for name, reason in failures.items()))
            raise RuntimeError(f'{", ".join(locking)} 호스트에서 GFS2 잠금 리소스가 시작되지 않았습니다.')
        time.sleep(3)
