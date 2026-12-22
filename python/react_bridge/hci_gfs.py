"""Add GFS2 to the existing HCI Pacemaker cluster on shared external LUNs."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
import socket
import sys
import time
import xml.etree.ElementTree as ET

import gfs_cluster as pcs
from cloud_center import require_local_center
from operations import checked, flag
from progress import emit
from tasks import save

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from gfs_devices import LUN_ID, mkfs_sizes
from gfs_writesame import protect_disks

STATE = Path('/var/lib/ablestack/hci-gfs')
LUN_TOOL = 'gfs/hci_luns.py'


def members(a):
    profile = a.cluster()
    if profile.get('type') != 'ablestack-hci':
        raise ValueError('이 작업은 ABLESTACK-HCI의 외부 GFS2 추가에 사용합니다.')
    require_local_center(a)
    if len([value for value in profile.get('pcsCluster', {}).values() if value]) < 3:
        raise ValueError('외부 GFS2를 구성할 호스트의 기존 PCS 구성을 확인해 주세요.')
    return pcs.nodes_for(profile)


def add(a, body):
    owner = next(iter(members(a)))
    if owner != socket.gethostname().split('.')[0]:
        return a.success(a.tool('react_bridge/hci_gfs.py', target=owner, timeout=1800,
                                stdin=json.dumps(body).encode()))
    return apply(a, body)


def inventory_on(a, node):
    try:
        return {disk['id']: disk for disk in checked(a, LUN_TOOL, ['inventory'], target=node, timeout=90)['val']['blockdevices']}
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError(f'{node} 호스트의 외부 LUN을 조회하지 못했습니다. {error}') from None


def validate_luns(a, nodes, disks, wanted_sizes=None, owned=False):
    sizes = dict(wanted_sizes or {})
    for node in nodes:
        available = inventory_on(a, node)
        for path in disks:
            disk = available.get(path)
            if not disk or sizes.setdefault(path, disk['size_bytes']) != disk['size_bytes']:
                raise ValueError(f'{node} 호스트에서 동일한 WWID와 크기의 LUN을 찾을 수 없습니다. {path}')
            if disk['blocked'] or (disk['in_use'] and not owned):
                raise ValueError(f'{node} 호스트에서 새 GFS2에 사용할 수 없는 LUN입니다. {path}')
    return sizes


def report_rows(a, command, fields, *args):
    response = a.command([command, '--reportformat', 'json', '-o', fields, *args], timeout=45, record=False)
    return [row for section in json.loads(response)['report'] for rows in section.values() for row in rows]


def volume_groups(a):
    return {row['vg_name'].strip() for row in report_rows(a, 'vgs', 'vg_name')}


def plan_volume(a, directory, disks, sizes, configuration):
    reserved = volume_groups(a)
    reserved.update(json.loads(path.read_text())['vg'] for path in directory.glob('*.json'))
    resources = {item.get('id') for item in configuration.findall('./resources//*[@id]')}
    index = max((int(match[1]) for name in reserved if (match := re.fullmatch(r'vg_glue_(\d+)', name))), default=0) + 1
    while any(identifier in resources for identifier in resource_ids(f'glue-gfs-{index}')):
        index += 1
    return {'sizes': sizes, 'disks': disks, 'vg': f'vg_glue_{index}', 'lv': f'lv_glue_{index}',
            'name': f'glue-gfs-{index}', 'mount': f'/mnt/glue-gfs-{index}'}


def device(a, path):
    return a.command(['stat', '--dereference', '--format=%t:%T', '--', path], timeout=15, record=False).strip()


def verify_pvs(a, plan):
    pvs = report_rows(a, 'pvs', 'pv_name', '--select', 'vg_name=' + plan['vg'])
    seen = {device(a, row['pv_name'].strip()) for row in pvs}
    wanted = {device(a, path) for path in plan['disks']}
    if len(wanted) != len(plan['disks']) or seen != wanted:
        raise ValueError('기존 GFS2 볼륨 그룹의 물리 볼륨이 선택한 LUN과 일치하지 않습니다.')


def provision(a, plan, cluster, node_count, existing_vg):
    vg, lv, name = plan['vg'], plan['lv'], plan['name']
    volume = f'/dev/{vg}/{lv}'
    if not existing_vg:
        a.command(['vgcreate', '--shared', vg, *plan['disks']], timeout=90)
    verify_pvs(a, plan)
    a.command(['vgchange', '--lockstart', vg], timeout=90)
    volumes = {row['lv_name'].strip() for row in report_rows(a, 'lvs', 'lv_name', vg)}
    if volumes - {lv}:
        raise ValueError('기존 볼륨 그룹에 다른 논리 볼륨이 있습니다.')
    if lv not in volumes:
        a.command(['lvcreate', '--yes', '--activate', 'sy', '--type', 'linear', '-n', lv, '-l', '100%FREE', vg],
                  timeout=150)
    else:
        a.command(['lvchange', '--activate', 'sy', volume], timeout=90)
    signatures = json.loads(a.command(['wipefs', '--no-act', '--json', '--output', 'TYPE,LABEL', volume],
                                      timeout=30, record=False))['signatures']
    locktable = f'{cluster}:{name}'
    if not signatures:
        journal, group = mkfs_sizes(a.props().get('gfs', {}))
        a.command(['mkfs.gfs2', '-O', '-K', '-J', str(journal), '-r', str(group), '-j', str(node_count + 1),
                   '-p', 'lock_dlm', '-t', locktable, volume], timeout=240)
    elif any(item['type'] != 'gfs2' or item['label'] != locktable for item in signatures):
        raise ValueError('논리 볼륨에서 이 작업에 속하지 않는 파일시스템을 발견했습니다.')
    a.command(['lvchange', '--activate', 'n', volume], timeout=90)


def resource_ids(name):
    return (name, name + '-lvm', name + '-group', name + '-clone', name + '-after-locking', name + '-with-locking')


def create_resources(a, plan):
    vg, lv, name, mount = (plan[key] for key in ('vg', 'lv', 'name', 'mount'))
    existing = {item.get('id') for item in pcs.cib(a).iter()}
    if existing.intersection(resource_ids(name)):
        raise ValueError('추가할 GFS2 리소스 이름이 기존 Pacemaker 리소스와 충돌합니다.')
    clone_id = name + '-clone'
    root = ET.Element('configuration')
    resources = ET.SubElement(root, 'resources')
    clone = ET.SubElement(resources, 'clone', id=clone_id)
    meta = ET.SubElement(clone, 'meta_attributes', id=clone_id + '-meta')
    ET.SubElement(meta, 'nvpair', id=clone_id + '-interleave', name='interleave', value='true')
    group = ET.SubElement(clone, 'group', id=name + '-group')
    parameters = [
        (name + '-lvm', 'LVM-activate', {'vgname': vg, 'lvname': lv, 'activation_mode': 'shared',
                                      'vg_access_mode': 'lvmlockd'}),
        (name, 'Filesystem', {'device': f'/dev/{vg}/{lv}', 'directory': mount, 'fstype': 'gfs2', 'options': 'noatime'}),
    ]
    for identifier, kind, attrs in parameters:
        primitive = ET.SubElement(group, 'primitive', {'id': identifier, 'class': 'ocf', 'provider': 'heartbeat', 'type': kind})
        options = ET.SubElement(primitive, 'instance_attributes', id=identifier + '-params')
        for key, value in attrs.items():
            ET.SubElement(options, 'nvpair', id=f'{identifier}-{key}', name=key, value=value)
        ops = ET.SubElement(primitive, 'operations')
        ET.SubElement(ops, 'op', id=identifier + '-monitor', name='monitor', interval='30s',
                      timeout='120s', **{'on-fail': 'fence'})
    constraints = ET.SubElement(root, 'constraints')
    ET.SubElement(constraints, 'rsc_order', id=name + '-after-locking', first='glue-locking-clone', then=clone_id,
                  kind='Mandatory')
    ET.SubElement(constraints, 'rsc_colocation', id=name + '-with-locking', rsc=clone_id,
                  **{'with-rsc': 'glue-locking-clone', 'score': 'INFINITY'})
    a.command(['cibadmin', '--modify', '--scope', 'configuration', '--xml-pipe'],
              stdin=ET.tostring(root), timeout=30)


def verify_mounts(a, nodes, plan, seconds=150):
    deadline = time.monotonic() + seconds
    while True:
        root = pcs.status(a)
        names = pcs.current_nodes(root, nodes) if root is not None else None
        resources = root.findall('./resources//resource') if names else []
        missing = [host for host in nodes if not names or not any(item.get('id', '').split(':')[0] == plan['name']
                   and pcs.resource_started(item, {names[host]}) for item in resources)]
        if not missing:
            for node in nodes:
                a.command(['findmnt', '--noheadings', '--mountpoint', plan['mount'], '--types', 'gfs2'],
                          target=node, timeout=15, record=False)
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f'{", ".join(missing)} 호스트에서 GFS2 마운트를 확인하지 못했습니다. {plan["mount"]}')
        time.sleep(3)


@contextmanager
def operation_lock():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / 'operation.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('다른 외부 GFS2 스토리지 작업이 진행 중입니다.') from None
        yield


def apply(a, body):
    nodes = members(a)
    disks = body.get('disks')
    if (not isinstance(disks, list) or not 1 <= len(disks) <= 128
            or any(not isinstance(path, str) or not LUN_ID.fullmatch(path) for path in disks)
            or len(disks) != len(set(disks))):
        raise ValueError('서로 다른 외부 스토리지 LUN을 선택해 주세요.')
    if next(iter(nodes)) != socket.gethostname().split('.')[0]:
        raise ValueError('외부 GFS2 구성 담당 호스트를 확인해 주세요.')
    with operation_lock():
        return configure(a, nodes, sorted(disks), body.get('stonith', []))


def configure(a, nodes, disks, stonith):
    emit(a, '기존 Pacemaker 클러스터와 클라우드센터 가상머신을 확인합니다.')
    root, names = pcs.wait_for_cluster(a, nodes, seconds=15)
    if not pcs.resource_started(root.find(".//resource[@id='cloudcenter_res']"), set(names.values())):
        raise RuntimeError('기존 Pacemaker에서 클라우드센터 가상머신의 실행 상태를 확인해 주세요.')
    result = a.command(['corosync-cmapctl', '-g', 'totem.cluster_name'], timeout=10, record=False)
    cluster = result.partition(' = ')[2].strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', cluster):
        raise ValueError('Corosync 클러스터 이름을 확인할 수 없습니다.')
    configuration = pcs.cib(a)
    path = STATE / (hashlib.sha256('\0'.join(disks).encode()).hexdigest() + '.json')
    if path.exists():
        plan = json.loads(path.read_bytes())
    else:
        sizes = validate_luns(a, nodes, disks)
        plan = plan_volume(a, STATE, disks, sizes, configuration)
        save(path, plan)

    resource = configuration.find(f".//primitive[@id='{plan['name']}']")
    if resource is not None:
        if pcs.attributes(resource).get('device') != f'/dev/{plan["vg"]}/{plan["lv"]}':
            raise ValueError('기존 GFS2 리소스가 선택한 LUN의 볼륨과 일치하지 않습니다.')
        verify_pvs(a, plan)
        writesame = protect_disks(disks, nodes)
    else:
        existing_vg = plan['vg'] in volume_groups(a)
        if existing_vg:
            verify_pvs(a, plan)
        validate_luns(a, nodes, disks, wanted_sizes=plan['sizes'], owned=existing_vg)
        for node in nodes:
            checked(a, LUN_TOOL, ['check-mount', plan['mount']], target=node, timeout=30)

        def prepare_lvm():
            for node in nodes:
                checked(a, LUN_TOOL, ['prepare-lvm', *disks], target=node, timeout=90)

        if pcs.verify_fences(root, names, configuration):
            emit(a, '전체 호스트의 IPMI 펜싱과 공유 잠금을 구성합니다.')
            pcs.configure_fencing(a, nodes, stonith, prepare_lvm=prepare_lvm)
        else:
            a.command(['pcs', 'property', 'set', 'no-quorum-policy=freeze'], timeout=30)
            prepare_lvm()
            pcs.ensure_locking(a, configuration)
        pcs.wait_for_storage(a, nodes, pcs.cib(a), check_locking=True)
        validate_luns(a, nodes, disks, wanted_sizes=plan['sizes'], owned=existing_vg)
        emit(a, '전체 호스트에서 대상 LUN의 writesame 정책을 적용하고 확인합니다.')
        writesame = protect_disks(disks, nodes)
        emit(a, '선택한 LUN에 GFS2 볼륨과 Pacemaker 마운트 리소스를 생성합니다.')
        provision(a, plan, cluster, len(nodes), existing_vg)
        create_resources(a, plan)

    verify_mounts(a, nodes, plan)
    flag(a, 'bootstrap', 'gfs_configure', all_hosts=True)
    return {'code': 200, 'val': {'mount_point': plan['mount'], 'writesame': writesame}}


if __name__ == '__main__':
    import bridge

    try:
        result = apply(bridge, json.load(sys.stdin))
    except (ValueError, OSError, RuntimeError) as error:
        result = {'code': 500, 'message': str(error)}
    print(json.dumps(result, ensure_ascii=False))
