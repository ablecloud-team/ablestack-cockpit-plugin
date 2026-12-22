"""Find shared SCSI LUNs and prepare their local LVM configuration."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'disk'))
sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
from disk_initialize import device_stamp, nodes, real, refresh_partitions, reset_partition_table, validate_targets, vm_disks
from gfs_devices import LUN_ID, output
from lvm_initialize_policy import apply_lvm_policy

BY_ID = Path('/dev/disk/by-id')
TRANSPORTS = {'fc', 'fcoe', 'iscsi', 'sas', 'srp'}
PROTECTED_TYPES = {'linux_raid_member', 'ceph_bluestore', 'crypto_LUKS', 'swap', 'zfs_member'}


def signatures(path):
    return json.loads(output('wipefs', '--no-act', '--json', '--output', 'TYPE,USAGE,OFFSET,UUID', '--', path))['signatures']


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def protected_signature(item):
    return item['type'] in PROTECTED_TYPES or (item['type'] != 'LVM2_member' and item.get('usage') in ('raid', 'crypto'))


def erase_metadata(device, stable_id, path, disk_signatures, blocked):
    family = list(nodes(device))
    descendants = family[1:]
    partitions = [real(row['path']) for row in descendants if row['type'] == 'part']
    reason = ''
    if blocked or len(partitions) != len(descendants):
        reason = '다른 장치, 마운트 또는 가상머신이 사용 중인 LUN입니다.'
    elif any(row.get('fstype') in PROTECTED_TYPES for row in family):
        reason = 'RAID·암호화 등 기존 스토리지 구성이 있는 LUN입니다.'
    elif any(map(protected_signature, disk_signatures)):
        reason = 'RAID·암호화 등 기존 스토리지 구성이 있는 LUN입니다.'
    elif not (shutil.which('parted') or shutil.which('fdisk')):
        reason = '파티션 초기화에 parted 또는 fdisk가 필요합니다.'
    elif device['type'] == 'mpath' and partitions and not shutil.which('kpartx'):
        reason = '멀티패스 파티션 초기화에 kpartx가 필요합니다.'

    device_key = ''
    partition_signatures = []
    lvm_devices = {real(row['path']): '' for row in family if row.get('fstype') == 'LVM2_member'}
    lvm_devices.update({path: item.get('uuid') or '' for item in disk_signatures if item['type'] == 'LVM2_member'})
    if not reason:
        try:
            device_key = fingerprint((stable_id, path, int(device['size']), device_stamp(path)))
            for partition in sorted(set(partitions)):
                entries = signatures(partition)
                if any(protected_signature(item) or item.get('usage') == 'partition-table' for item in entries):
                    reason = '파티션에 기존 스토리지 구성 또는 중첩 파티션 테이블이 있습니다.'
                    break
                lvm_devices.update({partition: item.get('uuid') or '' for item in entries if item['type'] == 'LVM2_member'})
                partition_signatures.append((partition, device_stamp(partition), entries))
        except (OSError, ValueError):
            reason = 'LUN 또는 파티션 정보를 확인할 수 없습니다.'
    return {'device_key': device_key, 'identity': fingerprint((device_key, disk_signatures, partition_signatures)),
            'can_initialize': not reason and bool(partitions or disk_signatures or device.get('fstype') or device.get('pttype')),
            'erase_reason': reason, 'partitions': partitions, 'partition_stamps': {path: stamp for path, stamp, _ in partition_signatures},
            'lvm_devices': lvm_devices, 'required_paths': [], 'lvm_groups': []}


def inventory(for_initialize=False):
    disks = json.loads(output('lsblk', '--json', '--bytes', '--paths', '--output',
                              'NAME,PATH,TYPE,TRAN,SIZE,RO,RM,FSTYPE,PTTYPE,MOUNTPOINTS,MODEL,VENDOR'))['blockdevices']
    aliases = {}
    if BY_ID.is_dir():
        for path in sorted(BY_ID.iterdir()):
            if LUN_ID.fullmatch(str(path)) and not re.search(r'-part\d+$', path.name):
                aliases.setdefault(real(path), []).append(str(path))
    in_vms = vm_disks(include_inactive=True)
    result = {}
    for disk in disks:
        if disk.get('type') != 'disk' or disk.get('tran') not in TRANSPORTS:
            continue
        maps = [row for row in disk.get('children') or [] if row.get('type') == 'mpath']
        for device in maps or [disk]:
            prefixes = ('dm-uuid-mpath-',) if maps else ('wwn-', 'scsi-')
            path = real(device['path'])
            stable_id = next((link for prefix in prefixes for link in aliases.get(path, [])
                              if Path(link).name.startswith(prefix)), None)
            if not stable_id or not int(device.get('size') or 0):
                continue
            previous = result.get(stable_id, {})
            disk_signatures = signatures(stable_id)
            filesystem = bool(disk_signatures or device.get('children') or device.get('fstype') or device.get('pttype'))
            duplicate = not maps and previous and previous['path'] != path
            blocked = (previous.get('blocked') or duplicate or device.get('ro') or device.get('rm')
                       or any(row.get('ro') or any(row.get('mountpoints') or []) or real(row['path']) in in_vms
                              for row in nodes(disk)))
            reason = '같은 WWID가 여러 경로에서 조회됩니다. Multipath 동기화를 실행해 주세요.' if duplicate else ''
            if not reason:
                reason = '다른 장치 또는 호스트에서 사용 중입니다.' if blocked else '파티션 또는 파일시스템이 있습니다.' if filesystem else ''
            result[stable_id] = {'id': stable_id, 'path': path, 'name': Path(path).name, 'type': device['type'],
                                 'path_mode': 'multipath' if maps else 'single',
                                 'wwn': re.sub(r'^/dev/disk/by-id/(?:dm-uuid-mpath-|wwn-|scsi-)', '', stable_id),
                                 'transport': disk['tran'],
                                 'size_bytes': int(device['size']), 'size': f"{int(device['size']) / 1024**3:.1f} GiB",
                                 'model': disk.get('model'), 'vendor': disk.get('vendor'),
                                 'in_use': bool(filesystem or blocked), 'blocked': bool(blocked),
                                 'in_use_reason': reason}
            if for_initialize:
                result[stable_id].update(erase_metadata(device, stable_id, path, disk_signatures, blocked))
    if for_initialize:
        apply_lvm_policy(result.values(), in_vms)
    return {'code': 200, 'val': {'blockdevices': list(result.values())}}


def initialization_rows(allow_sas):
    disks = inventory(for_initialize=True)['val']['blockdevices']
    by_id = {row['id']: row for row in disks}
    for row in disks:
        required = set(row['required_paths'])
        pending = list(required)
        while pending:
            extra = set(by_id[pending.pop()]['required_paths']) - required
            required.update(extra)
            pending.extend(extra)
        row['required_paths'] = sorted(required)
    eligible = {row['id'] for row in disks if row['can_initialize'] and not row['erase_reason']
                and (allow_sas or row['transport'] != 'sas')}
    for row in disks:
        reason = row['erase_reason']
        if row['transport'] == 'sas' and not allow_sas:
            reason = '단일 호스트에서는 이 SAS 디스크가 공유 LUN인지 확인할 수 없습니다.'
        elif not set(row['required_paths']) <= eligible:
            reason = reason or '볼륨 그룹의 모든 LUN이 초기화 가능한 상태여야 합니다.'
        lvm_groups = sorted(row['lvm_groups'])
        group_names = ', '.join(name for name, *_ in lvm_groups if name)
        state = row['in_use_reason'] or '사용 가능한 빈 LUN'
        if row['lvm_devices'] and not reason:
            state = f'비활성 LVM · {group_names}' if group_names else '미할당 LVM 물리 볼륨'
        yield dict(row, path=row['id'], device=row['path'], label=f"{row['path']} · WWID {row['wwn']} · {row['size']}",
                   identity=fingerprint((row['identity'], lvm_groups, row['required_paths'])),
                   can_initialize=row['can_initialize'] and not reason, reason=reason or '이미 초기화된 LUN입니다.', state=state)


def validate_required_luns(rows):
    paths = {row['path'] for row in rows}
    for row in rows:
        if not set(row['required_paths']) <= paths:
            raise ValueError('같은 LVM 볼륨 그룹의 모든 LUN을 함께 선택해 주세요.')


def reread_lun(row):
    if row['type'] == 'mpath' and row['partitions']:
        output('kpartx', '-d', '-s', row['path'])
    refresh_partitions(row['device'])


def erase_lun(row):
    if real(row['path']) != row['device'] or fingerprint((row['id'], row['device'], row['size_bytes'], device_stamp(row['path']))) != row['device_key']:
        raise ValueError('초기화 대상 LUN이 변경되었습니다.')
    group_prefixes = tuple('LVM-' + uuid.replace('-', '') for _, uuid, *_ in row['lvm_groups'] if uuid)
    if group_prefixes:
        active = output('dmsetup', 'info', '--columns', '--noheadings', '--options', 'uuid').split()
        if any(uuid.startswith(group_prefixes) for uuid in active):
            raise ValueError('초기화 전에 LVM 논리 볼륨이 활성화되어 작업을 중단했습니다.')
    for path in row['partitions']:
        if device_stamp(path) != row['partition_stamps'][path]:
            raise ValueError(f'초기화 대상 파티션이 변경되었습니다. {path}')
        output('wipefs', '--all', '--lock=nonblock', '--', path)
    if row['type'] == 'mpath' and row['partitions']:
        output('kpartx', '-d', '-s', row['path'])
    reset_partition_table(row['path'])
    output('wipefs', '--all', '--lock=nonblock', '--', row['path'])


def erase_luns(request):
    rows = validate_targets(request, list(initialization_rows(request.get('allow_sas') is True)))
    validate_required_luns(rows)
    failures = set()
    results = []
    for row in rows:
        path = row['path']
        if path in failures:
            results.append({'path': path, 'status': 'failed', 'message': '같은 LVM 볼륨 그룹의 초기화 실패로 작업을 중단했습니다.'})
            continue
        try:
            erase_lun(row)
            results.append({'path': path, 'status': 'completed', 'message': '파티션 및 파일시스템 정보 삭제 완료'})
        except (OSError, ValueError, RuntimeError) as error:
            failures.update(row['required_paths'])
            results.append({'path': path, 'status': 'failed',
                            'message': f'초기화 도중 실패했습니다. 일부 데이터가 삭제되었을 수 있습니다. {error}'})
    return {'code': 200, 'results': results}


def verify_erase(request):
    allow_sas = request.get('allow_sas') is True
    rows = {row['path']: row for row in initialization_rows(allow_sas)}
    row = rows.get(request['path'])
    if not row or not row['device_key'] or row['device_key'] != request['device_key'] or row['blocked']:
        raise ValueError('초기화한 LUN의 장치 정보 또는 사용 상태가 변경되었습니다.')
    reread_lun(row)
    rows = {row['path']: row for row in initialization_rows(allow_sas)}
    current = rows.get(row['path'])
    if not current or current['device_key'] != row['device_key'] or current['in_use'] or current['erase_reason']:
        raise ValueError('초기화 후에도 파티션이나 파일시스템 정보가 남아 있습니다.')
    return {'code': 200}


def prepare_lvm(paths):
    from node_setup import atomic_write

    config = Path('/etc/lvm/lvm.conf')
    if not re.search(r'\buse_lvmlockd\s*=\s*1\b', output('lvmconfig', '--type', 'full', 'global/use_lvmlockd')):
        before = config.read_bytes()
        text, count = re.subn(r'^([ \t]*)#?[ \t]*use_lvmlockd[ \t]*=[ \t]*[01][ \t]*(?:#.*)?$',
                             r'\g<1>use_lvmlockd = 1', before.decode(), count=1, flags=re.M)
        if not count:
            text, count = re.subn(r'^[ \t]*global[ \t]*\{', r'\g<0>\n    use_lvmlockd = 1',
                                 text, count=1, flags=re.M)
        if not count:
            raise ValueError('LVM 설정에 global 항목이 없습니다.')
        mode = config.stat().st_mode & 0o777
        atomic_write(config, text.encode(), mode)
        try:
            output('restorecon', str(config))
            output('lvmconfig', '--validate')
            if not re.search(r'\buse_lvmlockd\s*=\s*1\b', output('lvmconfig', '--type', 'full', 'global/use_lvmlockd')):
                raise ValueError('LVM 공유 잠금 설정이 적용되지 않았습니다.')
        except (OSError, ValueError):
            atomic_write(config, before, mode)
            output('restorecon', str(config))
            raise
    if re.search(r'\buse_devicesfile\s*=\s*1\b', output('lvmconfig', '--type', 'full', 'devices/use_devicesfile')):
        for path in paths:
            output('lvmdevices', '--adddev', path)


def check_mount(path):
    mount = Path(path)
    if mount.is_symlink() or (mount.exists() and (not mount.is_dir() or any(mount.iterdir()))):
        raise ValueError(f'마운트 경로에 기존 파일이나 링크가 있습니다. {mount}')
    if str(mount) in output('findmnt', '--noheadings', '--raw', '--output', 'TARGET').splitlines():
        raise ValueError(f'마운트 경로가 이미 사용 중입니다. {mount}')


def rescan(multipath):
    for path in Path('/sys/class/scsi_host').glob('*/scan'):
        path.write_text('- - -\n')
    output('udevadm', 'settle', '--timeout=30', timeout=40)
    if multipath:
        if output('systemctl', 'show', '--property=ActiveState', '--value', 'multipathd.service') != 'active':
            output('mpathconf', '--enable')
            output('systemctl', 'enable', '--now', 'multipathd.service')
        else:
            output('multipathd', 'reconfigure')
    from gfs_writesame import reapply_registered
    output('udevadm', 'settle', '--timeout=30', timeout=40)
    reapply_registered()


if __name__ == '__main__':
    try:
        action, *args = sys.argv[1:]
        if action == 'inventory':
            result = inventory()
        elif action == 'initialize-list':
            result = {'code': 200, 'disks': list(initialization_rows(args == ['--shared-sas']))}
        elif action in ('initialize', 'verify-erase'):
            if os.geteuid() != 0:
                raise ValueError('디스크 초기화에는 관리자 권한이 필요합니다.')
            result = (erase_luns if action == 'initialize' else verify_erase)(json.load(sys.stdin))
        elif action == 'prepare-lvm':
            prepare_lvm(args)
            result = {'code': 200}
        elif action == 'check-mount':
            check_mount(args[0])
            result = {'code': 200}
        elif action in ('rescan', 'sync'):
            rescan(action == 'sync')
            result = {'code': 200}
        else:
            raise ValueError('지원하지 않는 외부 LUN 작업입니다.')
    except (ValueError, RuntimeError, OSError) as error:
        result = {'code': 500, 'message': str(error)}
    print(json.dumps(result, ensure_ascii=False))
