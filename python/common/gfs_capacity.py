"""Capacity checks for ABLESTACK-VM shared filesystems."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess


BYTES_PER_TB = 10**12
DEFAULT_MAX_FILESYSTEM_SIZE_TB = 64


def max_filesystem_size_tb(config_path):
    try:
        config = json.loads(Path(config_path).read_text())
    except FileNotFoundError:
        return DEFAULT_MAX_FILESYSTEM_SIZE_TB
    settings = config.get('gfs', {}) if isinstance(config, dict) else None
    limit = settings.get('max_filesystem_size_tb', DEFAULT_MAX_FILESYSTEM_SIZE_TB) if isinstance(settings, dict) else None
    if type(limit) is not int or limit <= 0:
        raise ValueError('ablestack.json의 gfs.max_filesystem_size_tb를 양의 정수(TB)로 설정해 주세요.')
    return limit


def output(*args, timeout=30):
    try:
        return subprocess.check_output(args, text=True, timeout=timeout, stderr=subprocess.PIPE,
                                       env={**os.environ, 'LC_ALL': 'C'}).strip()
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or f'종료 코드 {error.returncode}'
        raise ValueError(f'GFS2 용량 작업에 실패했습니다. {args[0]}: {detail}') from error
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'GFS2 용량 작업에 실패했습니다. {args[0]}: {error}') from error


def block_size(device):
    return int(output('blockdev', '--getsize64', '--', device))


def disk_bytes(disks):
    seen = set()
    total = 0
    for disk in disks:
        info = os.stat(disk)
        if not stat.S_ISBLK(info.st_mode) or info.st_rdev in seen:
            raise ValueError('서로 다른 블록 장치를 선택해 주세요.')
        seen.add(info.st_rdev)
        total += block_size(disk)
    return total


def lvm_rows(command, fields, *args):
    result = json.loads(output(command, '--reportformat', 'json', '--units', 'b', '--nosuffix', '-o', fields, *args))
    return next(iter(result['report'][0].values()))


def volume_geometry(volume):
    segments = lvm_rows('lvs', 'lv_size,vg_free_count,vg_extent_size,seg_start_pe,stripes', '--segments', '--', volume)
    segment = max(segments, key=lambda row: int(row['seg_start_pe']))
    return tuple(int(segment[field]) for field in ('lv_size', 'vg_free_count', 'vg_extent_size', 'stripes'))


def resize_devices(vg):
    rows = lvm_rows('pvs', 'pv_name,pv_size,pe_start', '--select', 'vg_name=' + vg)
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
        else:
            raise ValueError(f'GFS2 물리 볼륨의 원본 디스크를 확인할 수 없습니다. {pv}')
        devices.append((parent, pv, partition, int(row['pv_size']) + int(row['pe_start'])))
    if len({parent for parent, _, _, _ in devices}) != len(devices):
        raise ValueError('GFS2 원본 디스크마다 하나의 물리 볼륨만 확장할 수 있습니다.')
    return devices


def capacity_estimate(limit_tb, disks=(), volume=None, resize=False):
    if volume:
        size, free_extents, extent_size, _ = volume_geometry(volume)
        size += free_extents * extent_size
        if resize:
            # Disk bytes before partitioning are an upper bound on usable new extents.
            size += sum(max(0, block_size(parent) - used) for parent, _, _, used in resize_devices(volume.split('/')[0]))
        else:
            size += disk_bytes(disks)
    else:
        size = disk_bytes(disks) if disks else None
    return {'max_filesystem_size_tb': limit_tb, 'estimated_size_bytes': size,
            'allowed': size is None or size <= limit_tb * BYTES_PER_TB}


def require_capacity(limit_tb, size):
    if size is not None and size > limit_tb * BYTES_PER_TB:
        raise ValueError(f'GFS2 파일시스템의 최대 용량은 {limit_tb} TB입니다. 선택한 디스크 또는 확장 용량을 줄여 주세요.')


def check_creation_vg(vg, limit_tb):
    row, = lvm_rows('vgs', 'vg_free_count,vg_extent_size', '--', vg)
    require_capacity(limit_tb, int(row['vg_free_count']) * int(row['vg_extent_size']))


def extend_filesystem(volume, mount_point, config_path):
    source, fstype = output('findmnt', '--noheadings', '--raw', '--mountpoint', mount_point, '--output', 'SOURCE,FSTYPE').split()
    if fstype != 'gfs2' or not os.path.samefile(source, '/dev/' + volume):
        raise ValueError('선택한 논리 볼륨과 GFS2 마운트 경로가 일치하지 않습니다.')
    limit = max_filesystem_size_tb(config_path)
    size, free, extent_size, stripes = volume_geometry(volume)
    require_capacity(limit, size + free * extent_size)
    additional = free - free % stripes
    if additional:
        output('lvextend', '--extents', str(size // extent_size + additional), '--', volume, timeout=600)
    require_capacity(max_filesystem_size_tb(config_path), block_size('/dev/' + volume))
    output('gfs2_grow', mount_point, timeout=3600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disks', default='')
    parser.add_argument('--vg-name')
    parser.add_argument('--lv-name')
    parser.add_argument('--resize', action='store_true')
    args = parser.parse_args()
    properties = Path(__file__).resolve().parents[2] / 'tools/properties'
    try:
        profile = json.loads((properties / 'cluster.json').read_text())['clusterConfig']
        if profile['type'] != 'ablestack-vm':
            val = {'max_filesystem_size_tb': None, 'estimated_size_bytes': None, 'allowed': True}
        else:
            volume = f'{args.vg_name}/{args.lv_name}' if args.vg_name and args.lv_name else None
            if (args.resize or args.vg_name or args.lv_name) and volume is None:
                raise ValueError('확장할 GFS2 논리 볼륨을 확인해 주세요.')
            val = capacity_estimate(max_filesystem_size_tb(properties / 'ablestack.json'),
                                    args.disks.split(',') if args.disks else (), volume, args.resize)
        print(json.dumps({'code': 200, 'val': val}))
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({'code': 500, 'val': str(error)}))


if __name__ == '__main__':
    main()
