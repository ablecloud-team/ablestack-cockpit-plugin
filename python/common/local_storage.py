"""Provision and verify the XFS volume that hosts a Standalone CCVM."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from deployment_progress import run_step

VOLUME_GROUP = 'vg_glue'
LOGICAL_VOLUME = 'lv_glue'
VOLUME = '/dev/vg_glue/lv_glue'
MOUNT = '/mnt/glue'
FSTAB = Path('/etc/fstab')
DEVICE = re.compile(r'/dev/[A-Za-z0-9._-]+')


def query(argv, *, missing=False):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                            env=dict(os.environ, LC_ALL='C'))
    if result.returncode and not (missing and result.returncode == 1 and not result.stderr.strip()):
        reason = (result.stderr or result.stdout).strip()
        raise RuntimeError(f'{argv[0]} 조회 실패 · {reason or f"종료 코드 {result.returncode}"}')
    return result.stdout.strip()


def is_local_source(source):
    return source in (VOLUME, '/dev/mapper/vg_glue-lv_glue') or os.path.realpath(source) == os.path.realpath(VOLUME)


def mounted_source():
    status = query(['findmnt', '--noheadings', '--raw', '--mountpoint', MOUNT,
                    '--output', 'SOURCE,FSTYPE'], missing=True).split()
    if not status:
        return None
    if len(status) != 2 or status[1] != 'xfs' or not is_local_source(status[0]):
        raise ValueError(f'{MOUNT}에 로컬 XFS 볼륨 {VOLUME} 이외의 파일시스템이 마운트되어 있습니다.')
    return status[0]


def require_local_mount():
    if mounted_source() is None:
        raise RuntimeError(f'{VOLUME} XFS 볼륨이 {MOUNT}에 마운트되지 않았습니다.')


def disk_details(path):
    device = os.path.realpath(path)
    if not path.startswith('/dev/') or not DEVICE.fullmatch(device):
        raise ValueError(f'로컬 블록 디스크 경로를 확인해 주세요. {path}')
    output = query(['lsblk', '--json', '--paths', '--output', 'PATH,TYPE,MOUNTPOINTS,FSTYPE,RO', '--', device])
    rows = json.loads(output)['blockdevices']
    if len(rows) != 1 or rows[0]['path'] != device or rows[0]['type'] != 'disk' or rows[0]['ro']:
        raise ValueError(f'쓰기 가능한 전체 디스크를 선택해 주세요. {path}')
    return rows[0]


def partitions(disk):
    return disk.get('children') or []


def validate_new_disks(disks, physical_volumes):
    # A mounted descendant or a device-mapper holder can be backed by a selected disk.
    for disk in disks:
        devices = [disk, *partitions(disk)]
        for device in devices:
            if (device.get('children') and device is not disk
                    or device['type'] not in ('disk', 'part')
                    or any(device.get('mountpoints') or [])
                    or device.get('fstype') == 'swap'
                    or physical_volumes.get(device['path'])):
                raise ValueError(f'사용 중인 디스크 또는 볼륨 그룹에 속한 디스크입니다. {disk["path"]}')


def new_partitions(disks, physical_volumes):
    validate_new_disks(disks, physical_volumes)
    selected = []
    for disk in disks:
        device = disk['path']
        run_step(f'{device} 파티션을 생성합니다.',
                 ['parted', '--script', device, 'mklabel', 'gpt', 'mkpart', 'primary', '0%', '100%', 'set', '1', 'lvm', 'on'])
        run_step(f'{device} 파티션 정보를 갱신합니다.', ['partprobe', device])
        run_step('파티션 장치가 준비되기를 기다립니다.', ['udevadm', 'settle', '--timeout=30'], timeout=40)
        children = partitions(disk_details(device))
        if len(children) != 1 or children[0]['type'] != 'part' or children[0].get('ro'):
            raise RuntimeError(f'{device}에서 새 LVM 파티션을 확인할 수 없습니다.')
        partition = children[0]['path']
        options = ['--force'] if partition in physical_volumes else []
        run_step(f'{partition} 물리 볼륨을 생성합니다.', ['pvcreate', '--yes', *options, partition])
        selected.append(partition)
    return selected


def configure_volume(disks, already_mounted):
    groups = query(['vgs', '--readonly', '--noheadings', '-o', 'vg_name']).split()
    report = json.loads(query(['pvs', '--readonly', '--reportformat', 'json', '-o', 'pv_name,vg_name']))
    physical_volumes = {os.path.realpath(pv['pv_name'].strip()): pv['vg_name'].strip()
                        for section in report['report'] for pv in section.get('pv', [])}
    if VOLUME_GROUP in groups:
        actual = {path for path, group in physical_volumes.items() if group == VOLUME_GROUP}
        matches = [{part['path'] for part in partitions(disk)} & actual for disk in disks]
        if not all(matches) or set().union(*matches) != actual:
            raise ValueError(f'선택한 디스크와 기존 {VOLUME_GROUP} 볼륨 그룹의 디스크가 일치하지 않습니다.')
    elif already_mounted:
        raise ValueError(f'마운트된 {MOUNT}의 볼륨 그룹을 확인할 수 없습니다.')
    else:
        selected = new_partitions(disks, physical_volumes)
        run_step(f'{VOLUME_GROUP} 볼륨 그룹을 생성합니다.', ['vgcreate', VOLUME_GROUP, *selected])

    volumes = query(['lvs', '--readonly', '--noheadings', '-o', 'lv_name', '--select', f'vg_name={VOLUME_GROUP}']).split()
    if LOGICAL_VOLUME not in volumes:
        if volumes:
            raise ValueError(f'{VOLUME_GROUP} 볼륨 그룹에 다른 논리 볼륨이 있습니다.')
        run_step(f'{LOGICAL_VOLUME} 논리 볼륨을 생성합니다.',
                 ['lvcreate', '--yes', '--name', LOGICAL_VOLUME, '--extents', '100%FREE', VOLUME_GROUP])
    elif not already_mounted:
        run_step(f'{LOGICAL_VOLUME} 논리 볼륨을 활성화합니다.', ['lvchange', '--activate', 'y', VOLUME])


def filesystem_type():
    result = subprocess.run(['blkid', '--probe', '--match-tag', 'TYPE', '--output', 'value', VOLUME],
                            capture_output=True, text=True, timeout=30)
    if result.returncode == 2 and not result.stderr.strip():
        return ''
    if result.returncode:
        raise RuntimeError(f'{VOLUME} 파일시스템 확인에 실패했습니다. {result.stderr.strip()}')
    return result.stdout.strip()


def updated_fstab(original):
    lines = []
    found = False
    for line in original.splitlines(keepends=True):
        fields = line.partition('#')[0].split()
        if len(fields) >= 2 and fields[1] == MOUNT:
            if len(fields) < 3 or fields[2] != 'xfs' or not is_local_source(fields[0]):
                raise ValueError(f'/etc/fstab의 {MOUNT} 항목이 로컬 스토리지 설정과 충돌합니다.')
            if found:
                continue
            found = True
        lines.append(line)
    current = ''.join(lines)
    if found:
        return current
    return (current + ('\n' if current and not current.endswith('\n') else '')
            + f'{VOLUME} {MOUNT} xfs defaults 0 0\n')


def save_fstab(contents):
    owner = FSTAB.stat()
    descriptor, name = tempfile.mkstemp(prefix='.fstab-', dir=FSTAB.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'w') as out:
            out.write(contents)
            out.flush()
            os.fchown(out.fileno(), owner.st_uid, owner.st_gid)
            shutil.copystat(FSTAB, temporary)
            os.fsync(out.fileno())
        os.replace(temporary, FSTAB)
    finally:
        temporary.unlink(missing_ok=True)


def configure_local_storage(paths):
    if not paths or any(not path for path in paths):
        raise ValueError('구성할 로컬 스토리지 디스크를 선택해 주세요.')
    disks = [disk_details(path) for path in paths]
    if len({disk['path'] for disk in disks}) != len(disks):
        raise ValueError('같은 물리 디스크가 두 번 이상 선택되었습니다.')
    original = FSTAB.read_text()
    boot_mounts = updated_fstab(original)
    already_mounted = mounted_source()
    configure_volume(disks, already_mounted)
    if not already_mounted:
        fstype = filesystem_type()
        if not fstype:
            run_step(f'{VOLUME}에 XFS 파일시스템을 생성합니다.', ['mkfs.xfs', '-K', VOLUME], timeout=900)
        elif fstype != 'xfs':
            raise ValueError(f'{VOLUME}에 기존 {fstype} 파일시스템이 있습니다.')
        Path(MOUNT).mkdir(parents=True, exist_ok=True)
        run_step(f'{MOUNT}에 로컬 스토리지를 마운트합니다.', ['mount', '-t', 'xfs', VOLUME, MOUNT])
    require_local_mount()
    if boot_mounts != original:
        save_fstab(boot_mounts)
    run_step('부팅 시 로컬 스토리지 마운트 설정을 적용합니다.', ['systemctl', 'daemon-reload'])
