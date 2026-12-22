"""Validate shared LUNs on every host before initializing them once."""
import json
from pathlib import Path
import socket
import sys
from subprocess import TimeoutExpired

from hci_gfs import LUN_ID, LUN_TOOL, members, operation_lock, pcs
from progress import emit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'disk'))
from disk_initialize import CONFIRMATION, validate_targets


def storage_nodes(a):
    kind = a.cluster().get('type')
    if kind == 'ablestack-hci':
        return members(a)
    if kind == 'ablestack-vm':
        return pcs.nodes_for(a.cluster())
    raise ValueError('외부 GFS2 스토리지를 사용하는 HCI 또는 VM에서 실행해 주세요.')


def host_inventory(a, nodes, host=None):
    args = ['initialize-list', *(['--shared-sas'] if len(nodes) > 1 else [])]
    try:
        return a.success(a.tool(LUN_TOOL, args, target=host, timeout=90))['disks']
    except (OSError, RuntimeError, ValueError, TimeoutExpired) as error:
        raise RuntimeError(f'{host or socket.gethostname()} 호스트의 초기화 가능 LUN을 확인하지 못했습니다. {error}') from None


def inventory(a):
    nodes = storage_nodes(a)
    rows = [row for row in host_inventory(a, nodes) if row['in_use']]
    local = socket.gethostname().split('.')[0]
    for host in nodes:
        eligible = [row for row in rows if row['can_initialize']]
        if host == local or not eligible:
            continue
        try:
            candidates = {row['path']: row for row in host_inventory(a, nodes, host)}
        except RuntimeError as error:
            for row in eligible:
                row.update(can_initialize=False, reason=str(error))
            break
        for row in eligible:
            try:
                validate_peer(host, row, candidates.get(row['path']))
            except ValueError as error:
                row.update(can_initialize=False, reason=str(error))
    allowed = {row['path'] for row in rows if row['can_initialize']}
    for row in rows:
        if row['can_initialize'] and not set(row['required_paths']) <= allowed:
            row.update(can_initialize=False, reason='볼륨 그룹의 모든 LUN이 초기화 가능한 상태여야 합니다.')
    fields = ('path', 'identity', 'label', 'can_initialize', 'reason', 'state', 'required_paths')
    return {'code': 200, 'hostname': socket.gethostname(), 'disks': [{key: row[key] for key in fields} for row in rows]}


def initialize(a, request):
    nodes = storage_nodes(a)
    owner = next(iter(nodes))
    host = socket.gethostname().split('.')[0]
    if host != owner:
        return a.success(a.tool('react_bridge/gfs_initialize.py', target=owner, timeout=3600,
                                stdin=json.dumps({'origin': host, 'request': request}).encode()))
    return apply(a, request, host)


def validate_peer(host, row, peer):
    path = row['path']
    if not peer or peer['size_bytes'] != row['size_bytes']:
        raise ValueError(f'{host} 호스트에서 동일한 WWID와 용량의 LUN을 확인할 수 없습니다. {path}')
    if not peer['can_initialize']:
        raise ValueError(f'{host} 호스트에서 LUN을 초기화할 수 없습니다. {path} · {peer["reason"]}')
    if peer['required_paths'] != row['required_paths'] or peer['lvm_groups'] != row['lvm_groups']:
        raise ValueError(f'{host} 호스트의 LVM 구성 정보가 일치하지 않습니다. {path}')


def snapshot(a, nodes, origin, request):
    original = validate_targets(request, host_inventory(a, nodes, origin))
    selected = {row['path']: {origin: row} for row in original}
    if any(not set(row['required_paths']) <= selected.keys() for row in original):
        raise ValueError('같은 LVM 볼륨 그룹의 모든 LUN을 함께 선택해 주세요.')
    for host in nodes:
        if host == origin:
            continue
        disks = {row['path']: row for row in host_inventory(a, nodes, host)}
        for path, matches in selected.items():
            peer = disks.get(path)
            validate_peer(host, matches[origin], peer)
            matches[host] = peer
    return selected


def verify_on_hosts(a, path, matches, allow_sas):
    failures = []
    for host, row in matches.items():
        body = {'path': path, 'device_key': row['device_key'], 'allow_sas': allow_sas}
        try:
            a.success(a.tool(LUN_TOOL, ['verify-erase'], target=host, stdin=json.dumps(body).encode(), timeout=90))
        except (OSError, ValueError, RuntimeError, TimeoutExpired) as error:
            failures.append(f'{host} · {error}')
    if failures:
        raise RuntimeError('일부 호스트에서 LUN 상태를 갱신하거나 검증하지 못했습니다. ' + ' / '.join(failures))


def apply(a, request, origin):
    nodes = storage_nodes(a)
    if origin not in nodes or next(iter(nodes)) != socket.gethostname().split('.')[0]:
        raise ValueError('외부 GFS2 초기화 담당 호스트를 확인해 주세요.')
    if request.get('confirmation') != CONFIRMATION:
        raise ValueError(f'확인 문구를 정확히 입력하세요. {CONFIRMATION}')

    with operation_lock():
        # Reject the entire selection before touching any LUN.
        selected = snapshot(a, nodes, origin, request)
        verified = snapshot(a, nodes, origin, request)
        for path, matches in selected.items():
            if any(verified[path][host]['identity'] != row['identity'] for host, row in matches.items()):
                raise ValueError('초기화 확인 후 LUN 정보가 변경되었습니다. 목록을 다시 확인하세요.')
        write_request = {'confirmation': CONFIRMATION, 'devices': request['devices'], 'allow_sas': len(nodes) > 1}
        emit(a, f'외부 GFS2 LUN {len(selected)}개를 초기화합니다.')
        try:
            result = a.success(a.tool(LUN_TOOL, ['initialize'], target=origin,
                                      stdin=json.dumps(write_request).encode(), timeout=1800))
        except (OSError, ValueError, RuntimeError, TimeoutExpired) as error:
            raise RuntimeError(f'초기화 결과를 확인하지 못했습니다. 일부 데이터가 삭제되었을 수 있습니다. {error}') from None
        results = {row['path']: row for row in result['results']}
        if results.keys() != selected.keys():
            raise RuntimeError('일부 LUN의 초기화 결과를 확인하지 못했습니다. 장치 상태를 확인해 주세요.')
        for path, row in results.items():
            if row['status'] == 'completed':
                try:
                    verify_on_hosts(a, path, selected[path], write_request['allow_sas'])
                except RuntimeError as error:
                    row.update(status='failed', message=f'데이터 삭제 후 장치 상태 검증에 실패했습니다. {error}')
        return {'code': 200, 'success': all(row['status'] == 'completed' for row in results.values()),
                'results': list(results.values())}


if __name__ == '__main__':
    import bridge

    try:
        body = json.load(sys.stdin)
        result = apply(bridge, body['request'], body['origin'])
    except (OSError, ValueError, RuntimeError, TimeoutExpired) as error:
        result = {'code': 500, 'message': str(error)}
    print(json.dumps(result, ensure_ascii=False))
