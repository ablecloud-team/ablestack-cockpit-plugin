"""Find shared SCSI LUNs and prepare their local LVM configuration."""
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'disk'))
sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
from disk_initialize import nodes, real, vm_disks
from gfs_devices import LUN_ID, output

BY_ID = Path('/dev/disk/by-id')
TRANSPORTS = {'fc', 'fcoe', 'iscsi', 'sas', 'srp'}


def inventory():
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
            signatures = json.loads(output('wipefs', '--no-act', '--json', '--', stable_id))['signatures']
            filesystem = bool(signatures or device.get('children') or device.get('fstype') or device.get('pttype'))
            duplicate = not maps and previous and previous['path'] != path
            blocked = (previous.get('blocked') or duplicate or device.get('ro') or device.get('rm')
                       or any(any(row.get('mountpoints') or []) or real(row['path']) in in_vms for row in nodes(disk)))
            reason = '같은 WWID가 여러 경로에서 조회됩니다. Multipath 동기화를 실행해 주세요.' if duplicate else ''
            if not reason and (filesystem or blocked):
                reason = '파티션, 파일시스템 또는 사용 중인 장치가 있습니다.'
            result[stable_id] = {'id': stable_id, 'path': path, 'name': Path(path).name, 'type': device['type'],
                                 'path_mode': 'multipath' if maps else 'single',
                                 'size_bytes': int(device['size']), 'size': f"{int(device['size']) / 1024**3:.1f} GiB",
                                 'model': disk.get('model'), 'vendor': disk.get('vendor'),
                                 'in_use': bool(filesystem or blocked), 'blocked': bool(blocked),
                                 'in_use_reason': reason}
    return {'code': 200, 'val': {'blockdevices': list(result.values())}}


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


if __name__ == '__main__':
    try:
        action, *args = sys.argv[1:]
        if action == 'inventory':
            result = inventory()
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
