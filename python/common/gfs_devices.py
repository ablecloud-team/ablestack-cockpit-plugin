"""Block-device validation and safe growth of GFS2 logical volumes."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

LUN_ID = re.compile(r'/dev/disk/by-id/(?:dm-uuid-mpath-|wwn-|scsi-)[A-Za-z0-9_.:+-]+')


def mkfs_sizes(config):
    journal, group = 512, 1024
    try:
        value = int(config.get('journal_size_mb', journal))
        if 8 <= value <= 1024 and value & (value - 1) == 0:
            journal = value
        value = int(config.get('resource_group_size_mb', group))
        if 32 <= value <= 2048:
            group = value
    except (TypeError, ValueError, AttributeError):
        pass
    return journal, group


def output(*args, timeout=30):
    try:
        return subprocess.check_output(args, text=True, timeout=timeout, stderr=subprocess.PIPE,
                                       env={**os.environ, 'LC_ALL': 'C'}).strip()
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or f'종료 코드 {error.returncode}'
        raise ValueError(f'GFS2 장치 작업에 실패했습니다. {args[0]}: {detail}') from error
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'GFS2 장치 작업에 실패했습니다. {args[0]}: {error}') from error


def format_capacity_bytes(value):
    size = float(value)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'):
        if size < 1024:
            return f'{size:.2f}'.rstrip('0').rstrip('.') + f' {unit}'
        size /= 1024
    return f'{size:.2f}'.rstrip('0').rstrip('.') + ' EiB'


def gfs_mount_capacities(mountpoints):
    if not mountpoints:
        return {}
    try:
        result = subprocess.run(['df', '--block-size=1', '--type=gfs2', '--output=size,used,avail,target',
                                 '--', *mountpoints], text=True, timeout=8, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env={**os.environ, 'LC_ALL': 'C'})
    except (OSError, subprocess.TimeoutExpired):
        return {}

    capacities = {}
    for line in result.stdout.splitlines()[1:]:
        try:
            total, used, available, mountpoint = line.split(maxsplit=3)
            total, used, available = int(total), int(used), int(available)
        except ValueError:
            continue
        if mountpoint in mountpoints and total > 0 and used >= 0:
            capacities[mountpoint] = {
                'total_capacity': format_capacity_bytes(total),
                'used_capacity': format_capacity_bytes(used),
                'available_capacity': format_capacity_bytes(max(0, available)),
                'usage_percentage': f'{used * 100 / total:.2f} %',
            }
    return capacities


def validate_block_devices(disks):
    seen = set()
    for disk in disks:
        info = os.stat(disk)
        if not stat.S_ISBLK(info.st_mode) or info.st_rdev in seen:
            raise ValueError('서로 다른 블록 장치를 선택해 주세요.')
        seen.add(info.st_rdev)


def lvm_rows(command, fields, *args):
    result = json.loads(output(command, '--reportformat', 'json', '--units', 'b', '--nosuffix', '-o', fields, *args))
    return next(iter(result['report'][0].values()))


def volume_geometry(volume):
    segments = lvm_rows('lvs', 'lv_size,vg_free_count,vg_extent_size,seg_start_pe,stripes', '--segments', '--', volume)
    segment = max(segments, key=lambda row: int(row['seg_start_pe']))
    return tuple(int(segment[field]) for field in ('lv_size', 'vg_free_count', 'vg_extent_size', 'stripes'))


def resize_devices(vg, *, allow_whole_disk=False):
    rows = lvm_rows('pvs', 'pv_name', '--select', 'vg_name=' + vg)
    if not rows:
        raise ValueError('GFS2 물리 볼륨을 찾을 수 없습니다.')
    devices = []
    for row in rows:
        pv = row['pv_name']
        device = os.stat(pv).st_rdev
        sysfs = Path(f'/sys/dev/block/{os.major(device)}:{os.minor(device)}').resolve(strict=True)
        if (sysfs / 'partition').is_file():
            partition = int((sysfs / 'partition').read_text())
            parent = '/dev/' + sysfs.parent.name
        elif (sysfs / 'dm/uuid').is_file() and (uuid := (sysfs / 'dm/uuid').read_text()).startswith('part') and '-mpath-' in uuid:
            partition = int(uuid.split('-', 1)[0].removeprefix('part'))
            parent = '/dev/disk/by-id/dm-uuid-' + uuid.split('-', 1)[1].strip()
        elif allow_whole_disk:
            parent, partition = pv, None
        else:
            raise ValueError(f'GFS2 물리 볼륨의 원본 디스크를 확인할 수 없습니다. {pv}')
        devices.append((parent, pv, partition))
    if len({parent for parent, _, _ in devices}) != len(devices):
        raise ValueError('GFS2 원본 디스크마다 하나의 물리 볼륨만 확장할 수 있습니다.')
    return devices


def extend_filesystem(volume, mount_point):
    source, fstype = output('findmnt', '--noheadings', '--raw', '--mountpoint', mount_point, '--output', 'SOURCE,FSTYPE').split()
    if fstype != 'gfs2' or not os.path.samefile(source, '/dev/' + volume):
        raise ValueError('선택한 논리 볼륨과 GFS2 마운트 경로가 일치하지 않습니다.')
    size, free, extent_size, stripes = volume_geometry(volume)
    additional = free - free % stripes
    if additional:
        output('lvextend', '--extents', str(size // extent_size + additional), '--', volume, timeout=600)
    output('gfs2_grow', mount_point, timeout=3600)
