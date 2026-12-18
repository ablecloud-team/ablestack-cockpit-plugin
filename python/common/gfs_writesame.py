#!/usr/bin/python3
"""WWID-scoped SCSI zeroing policy for GFS2 management and Pacemaker startup."""
import errno
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from gfs_devices import lvm_rows, output

SYS = Path('/sys')
RULES = Path('/etc/udev/rules.d/98-ablestack-gfs-zeroing.rules')
LOCK = Path('/run/lock/ablestack-gfs-writesame.lock')
HEADER = '# ABLESTACK GFS2 writesame '
MODE = 'writesame'
WWID = re.compile(r'[A-Za-z0-9_.:+,@=-][A-Za-z0-9_.:+,@= -]*')
MAP_ID = re.compile(r'mpath-[A-Za-z0-9_.:+,@=-]+')
HCTL = re.compile(r'\d+:\d+:\d+:\d+')


def sys_block(device):
    info = os.stat(device)
    if not stat.S_ISBLK(info.st_mode):
        raise ValueError(f'{device}: 블록 장치가 아닙니다.')
    return (SYS / 'dev/block' / f'{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}').resolve(strict=True)


def attribute(path):
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ''


def parent_disk(block):
    if (block / 'partition').is_file():
        return block.parent
    if re.fullmatch(r'part\d+-mpath-.+', attribute(block / 'dm/uuid')):
        parents = list((block / 'slaves').iterdir())
        if len(parents) != 1:
            raise ValueError(f'{block.name}: multipath 파티션의 원본 장치를 확인하지 못했습니다.')
        return parents[0].resolve(strict=True)
    return block


def usb_backed(device):
    return any((ancestor / 'subsystem').resolve().name == 'usb' for ancestor in device.resolve().parents)


def scsi_wwid(block):
    if usb_backed(block):
        raise ValueError(f'/dev/{block.name}: USB 장치는 GFS2 LUN으로 사용할 수 없습니다.')
    device = (block / 'device').resolve()
    if not HCTL.fullmatch(device.name):
        return None
    wwid = attribute(device / 'wwid')
    if not WWID.fullmatch(wwid):
        raise ValueError(f'/dev/{block.name} ({device.name}): SCSI WWID를 확인하지 못했습니다.')
    return wwid


def identify(device, *, whole=False):
    """Normalize a PV, whole disk, or alias to the WWID of the underlying SCSI LUN."""
    source = sys_block(device)
    block = parent_disk(source)
    if whole and source != block:
        raise ValueError('GFS2 생성에는 파티션 대신 전체 LUN을 선택해 주세요.')
    uuid = attribute(block / 'dm/uuid')
    if uuid.startswith('mpath-'):
        if not MAP_ID.fullmatch(uuid):
            raise ValueError(f'{device}: multipath UUID 형식을 확인하지 못했습니다.')
        ids = {scsi_wwid(path.resolve(strict=True)) for path in (block / 'slaves').iterdir()}
        if len(ids) != 1 or None in ids:
            raise ValueError(f'{device} ({uuid}): multipath 하위 경로의 SCSI WWID가 없거나 일치하지 않습니다.')
        return ids.pop(), uuid
    if uuid:
        raise ValueError(f'{device} ({uuid}): GFS2 PV의 원본 LUN을 확인할 수 없는 device-mapper 장치입니다.')
    return scsi_wwid(block), ''


def stable_disk(device, uuid):
    if uuid:
        return '/dev/disk/by-id/dm-uuid-' + uuid
    return '/dev/' + parent_disk(sys_block(device)).name


def selected_luns(disks, *, unique=False, whole=False):
    devices = {}
    for disk in disks:
        try:
            wwid, uuid = identify(disk, whole=whole)
        except (OSError, ValueError) as error:
            raise ValueError(f'{socket.gethostname()} · {disk} · {error}') from None
        if wwid is None:
            continue
        if wwid in devices and (unique or devices[wwid] != uuid):
            raise ValueError(f'{socket.gethostname()} · {wwid} · {disk}: 같은 LUN이 중복 선택되었습니다.')
        devices[wwid] = uuid
    return devices


def vg_pvs(vg):
    rows = lvm_rows('pvs', 'pv_name', '--select', 'vg_name=' + vg)
    if not rows:
        raise ValueError(f'{vg}: GFS2 물리 볼륨을 찾을 수 없습니다.')
    return [row['pv_name'].strip() for row in rows]


def mounted_volume(mount_point):
    result = output('findmnt', '--noheadings', '--raw', '--mountpoint', mount_point, '--output', 'SOURCE,FSTYPE')
    source, fstype = result.rsplit(maxsplit=1)
    if fstype != 'gfs2':
        raise ValueError(f'{mount_point}: 마운트된 GFS2가 아닙니다.')
    rows = lvm_rows('lvs', 'vg_name,lv_name', '--', source)
    if len(rows) != 1:
        raise ValueError(f'{mount_point}: GFS2 볼륨 그룹을 확인하지 못했습니다.')
    return rows[0]['vg_name'].strip(), rows[0]['lv_name'].strip()


def cluster_luns(mount_point):
    vg, _ = mounted_volume(mount_point)
    resources = ET.fromstring(output('cibadmin', '--query', '--scope', 'resources'))
    # Both Cockpit provisioners name the filesystem group after the GFS resource.
    # Match its shared LVM activation resource so unrelated filesystems are excluded.
    groups = {group.get('id'): group for group in resources.iter('group')}
    volumes = {vg}
    for filesystem in resources.iter('primitive'):
        if filesystem.get('type') != 'Filesystem':
            continue
        attrs = {row.get('name'): row.get('value') for row in filesystem.findall('instance_attributes/nvpair')}
        group = groups.get(filesystem.get('id', '') + '-group')
        if attrs.get('fstype') != 'gfs2' or group is None:
            continue
        for activation in group.iterfind("primitive[@type='LVM-activate']"):
            config = {row.get('name'): row.get('value') for row in activation.findall('instance_attributes/nvpair')}
            if config.get('vg_access_mode') == 'lvmlockd' and config.get('vgname'):
                volumes.add(config['vgname'])
    return selected_luns(pv for volume in sorted(volumes) for pv in vg_pvs(volume))


def cluster_hosts(profile):
    hosts = [host.get('hostname') or host.get('ablecube') for host in profile['clusterConfig']['hosts']]
    if not hosts or not all(hosts):
        raise ValueError('GFS2 클러스터의 전체 호스트를 확인하지 못했습니다.')
    return hosts


def policy_for(devices):
    return {wwid: {'map': uuid, 'minimum': 1} for wwid, uuid in devices.items()}


def rule_contents(policy):
    lines = [HEADER + json.dumps(policy, sort_keys=True)]
    for wwid in sorted(policy):
        lines.append(f'ACTION=="add|change", SUBSYSTEM=="scsi_disk", ATTRS{{wwid}}=="{wwid}", '
                     f'ATTR{{zeroing_mode}}="{MODE}"')
        # Device revalidation can emit a block change rather than a scsi_disk change.
        lines.append(f'ACTION=="change", SUBSYSTEM=="block", ENV{{DEVTYPE}}=="disk", SUBSYSTEMS=="scsi", '
                     f'ATTRS{{wwid}}=="{wwid}", ATTR{{device/scsi_disk/*/zeroing_mode}}="{MODE}"')
    return '\n'.join(lines) + '\n'


def load_policy():
    try:
        contents = RULES.read_text()
    except FileNotFoundError:
        return {}
    header = contents.split('\n', 1)[0]
    if not header.startswith(HEADER):
        raise ValueError(f'{RULES}: ABLESTACK 규칙 파일을 확인할 수 없습니다.')
    policy = json.loads(header[len(HEADER):])
    validate_policy(policy)
    if contents != rule_contents(policy):
        raise ValueError(f'{RULES}: WWID 정책과 udev 규칙이 일치하지 않습니다.')
    return policy


def validate_policy(policy):
    if not isinstance(policy, dict):
        raise ValueError('잘못된 GFS2 WWID 정책입니다.')
    for wwid, entry in policy.items():
        if (not WWID.fullmatch(wwid) or not isinstance(entry, dict) or
                not isinstance(entry.get('map'), str) or (entry['map'] and not MAP_ID.fullmatch(entry['map'])) or
                type(entry.get('minimum')) is not int or entry['minimum'] < 1):
            raise ValueError(f'{wwid}: 잘못된 GFS2 WWID 정책입니다.')


def save_policy(policy):
    with tempfile.NamedTemporaryFile(mode='w', dir=RULES.parent, delete=False) as temp:
        path = Path(temp.name)
        try:
            temp.write(rule_contents(policy))
            temp.flush()
            os.fsync(temp.fileno())
            path.chmod(0o644)
            path.replace(RULES)
        finally:
            path.unlink(missing_ok=True)
    output('restorecon', str(RULES))
    output('udevadm', 'control', '--reload-rules')


def scsi_paths(policy):
    paths = {wwid: {} for wwid in policy}
    for disk in (SYS / 'class/scsi_disk').glob('*'):
        device = disk / 'device'
        if usb_backed(device):
            continue
        try:
            wwid = attribute(device / 'wwid')
        except OSError as error:
            if error.errno != errno.ENXIO:
                raise
            # Some SCSI devices expose this attribute without a WWID.
            # inventory still rejects any selected multipath map with an unmatched member.
            continue
        if wwid in paths:
            names = list((device / 'block').glob('*'))
            if len(names) != 1:
                # A newly discovered scsi_disk can precede registration of its block device.
                if not names:
                    continue
                raise ValueError(f'{wwid} · {disk.name}: SCSI 블록 경로가 여러 개입니다.')
            paths[wwid][disk.name] = names[0].name
    return paths


def inventory(policy):
    """Match only policy WWIDs, and verify that the kernel map contains those paths."""
    paths = scsi_paths(policy)
    maps = {}
    for block in (SYS / 'block').glob('dm-*'):
        uuid = attribute(block / 'dm/uuid')
        if uuid.startswith('mpath-'):
            maps[uuid] = block

    found = {}
    for wwid, target in policy.items():
        members = paths[wwid]
        locations = ', '.join(f'{hctl} /dev/{name}' for hctl, name in members.items()) or '없음'
        if len(members) < target['minimum']:
            raise ValueError(f'{wwid}: SCSI 경로 {len(members)}/{target["minimum"]}개 · {locations}')
        names = set(members.values())
        uuid = target['map']
        if uuid:
            block = maps.get(uuid)
            if block is None:
                raise ValueError(f'{wwid} · {uuid}: multipath 맵이 없습니다 · {locations}')
            slaves = {path.name for path in (block / 'slaves').iterdir()}
            if slaves != names:
                raise ValueError(f'{wwid} · {uuid}: multipath 경로와 SCSI WWID가 일치하지 않습니다 · '
                                 f'맵 {sorted(slaves)} · SCSI {locations}')
            path = f'/dev/disk/by-id/dm-uuid-{uuid}'
        else:
            if len(names) != 1 or any(names.intersection(path.name for path in (block / 'slaves').iterdir())
                                       for block in maps.values()):
                raise ValueError(f'{wwid}: 단일 SCSI LUN을 확인할 수 없습니다 · {locations}')
            path = f'/dev/{next(iter(names))}'
        for hctl, name in members.items():
            disk = SYS / 'class/scsi_disk' / hctl
            if not (disk / 'zeroing_mode').is_file():
                raise ValueError(f'{wwid} · {hctl} /dev/{name}: zeroing_mode 속성이 없습니다.')
            if attribute(disk / 'device/state') != 'running':
                raise ValueError(f'{wwid} · {hctl} /dev/{name}: SCSI 경로가 running 상태가 아닙니다.')
        found[wwid] = {'disk': path, 'paths': members}
    return found


def set_modes(found, *, write):
    originals = {}
    for wwid, item in found.items():
        originals[wwid] = {}
        for hctl, name in item['paths'].items():
            disk = SYS / 'class/scsi_disk' / hctl
            value = disk / 'zeroing_mode'
            try:
                if attribute(disk / 'device/wwid') != wwid:
                    raise ValueError('SCSI WWID가 변경되었습니다.')
                before = value.read_text().strip()
                if write and before != MODE:
                    value.write_text(MODE + '\n')
                actual = value.read_text().strip()
                if actual != MODE:
                    raise ValueError(f'zeroing_mode={actual}, expected {MODE}')
                originals[wwid][hctl] = before
            except (OSError, ValueError) as error:
                raise ValueError(f'{wwid} · {hctl} /dev/{name}: {error}') from None
    return originals


def merge_policy(stored, requested):
    result = dict(stored)
    for wwid, entry in requested.items():
        previous = stored.get(wwid, entry)
        result[wwid] = dict(entry, minimum=max(previous['minimum'], entry['minimum']))
    return result


def apply_local(requested):
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        saved = load_policy()
        merged = merge_policy(saved, requested)
        selected = {wwid: merged[wwid] for wwid in requested}
        found = inventory(selected)
        # Check that the kernel accepts the setting before adding the LUN to persistent policy.
        originals = set_modes(found, write=True)
        if merged != saved:
            save_policy(merged)
        else:
            output('udevadm', 'control', '--reload-rules')
        observed = inventory(selected)
        set_modes(observed, write=True)
        set_modes(observed, write=False)
        if found != observed:
            raise ValueError('GFS2 SCSI 경로 구성이 적용 중 변경되었습니다. 다시 실행해 주세요.')
        for wwid, entry in observed.items():
            entry['previous_modes'] = originals[wwid]
        return observed


def verify_local(policy):
    if not policy:
        return {}
    registered = load_policy()
    for wwid, entry in policy.items():
        saved = registered.get(wwid)
        if not saved or saved['map'] != entry['map'] or saved['minimum'] < entry['minimum']:
            raise ValueError(f'{wwid}: 이 LUN의 영구 udev 정책이 누락되었거나 일치하지 않습니다.')
    merged = merge_policy(registered, policy)
    observed = inventory({wwid: merged[wwid] for wwid in policy})
    set_modes(observed, write=False)
    return observed


def rescan_local(policy):
    found = inventory(policy)
    for wwid, entry in found.items():
        for hctl, name in entry['paths'].items():
            path = SYS / 'class/scsi_disk' / hctl / 'device'
            try:
                if attribute(path / 'wwid') != wwid:
                    raise ValueError('SCSI WWID가 변경되었습니다.')
                (path / 'rescan').write_text('1\n')
            except (OSError, ValueError) as error:
                raise ValueError(f'{wwid} · {hctl} /dev/{name}: {error}') from None
        if policy[wwid]['map']:
            block = sys_block(entry['disk'])
            alias = (block / 'dm/name').read_text().strip()
            result = output('multipathd', 'resize', 'map', alias)
            if result != 'ok':
                raise ValueError(f'{wwid} · {alias}: multipath 맵 크기 갱신 실패 · {result}')
    output('udevadm', 'settle', '--timeout=30', timeout=40)


def discover_local():
    for path in (SYS / 'class/scsi_host').glob('*/scan'):
        path.write_text('- - -\n')
    output('udevadm', 'settle', '--timeout=30', timeout=40)


def scan_local():
    discover_local()
    return reapply_registered()


def reapply_registered():
    policy = load_policy()
    return apply_local(policy) if policy else {}


def forget_local(wwid):
    if not WWID.fullmatch(wwid):
        raise ValueError(f'{wwid}: 잘못된 SCSI WWID입니다.')
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        policy = load_policy()
        if wwid in policy:
            del policy[wwid]
            save_policy(policy)
    return policy


def boot():
    if not load_policy():
        return {}
    deadline = time.monotonic() + 55
    while True:
        try:
            output('udevadm', 'settle', '--timeout=5', timeout=8)
            # Pacemaker can start in a degraded topology. Verify every path that can
            # already carry I/O; udev handles missing paths when they reappear.
            policy = load_policy()
            observed = {wwid: {'paths': paths} for wwid, paths in scsi_paths(policy).items()}
            set_modes(observed, write=True)
            set_modes(observed, write=False)
            return observed
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


def local_action(action, payload):
    if action == 'mounted':
        return cluster_luns(payload)
    if action == 'discover':
        return discover_local()
    if action == 'scan':
        return scan_local()
    if action == 'registered':
        return reapply_registered()
    if action == 'check':
        return verify_local(load_policy())
    validate_policy(payload)
    if action == 'probe':
        saved = load_policy()
        merged = merge_policy(saved, payload)
        return inventory({wwid: merged[wwid] for wwid in payload})
    if action == 'rescan':
        return rescan_local(payload)
    if action == 'apply':
        return apply_local(payload)
    if action == 'verify':
        return verify_local(payload)
    raise ValueError(f'지원하지 않는 writesame 작업입니다. {action}')


def on_host(host, action, payload=None):
    try:
        hostname = socket.gethostname()
        if not host or host in (hostname, hostname.split('.')[0]):
            return local_action(action, payload)
        sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
        from client import Client

        result = Client().execute(host, ['python3', str(Path(__file__).resolve()), action],
                                  stdin=json.dumps(payload).encode(), timeout=150)
        if result.returncode != 0:
            raise ValueError(result.stderr.decode().strip() or f'종료 코드 {result.returncode}')
        return json.loads(result.stdout)
    except (OSError, RuntimeError, ValueError, ET.ParseError, HTTPException) as error:
        raise ValueError(f'{host or socket.gethostname()} · {action} · {error}') from None


def protect_luns(devices, hosts, *, rescan=False):
    if not devices:
        return {}
    hosts = list(dict.fromkeys(hosts))
    if not hosts:
        raise ValueError('GFS2의 writesame 정책을 적용할 호스트가 없습니다.')
    policy = policy_for(devices)
    if rescan:
        for host in hosts:
            on_host(host, 'discover')
    # Probe every member before installing any policy. A peer with more paths
    # exposes a degraded multipath member even on the first installation.
    observed = {host: on_host(host, 'probe', policy) for host in hosts}
    for wwid, entry in policy.items():
        entry['minimum'] = max(len(luns[wwid]['paths']) for luns in observed.values())
    for host, luns in observed.items():
        for wwid, entry in policy.items():
            paths = luns[wwid]['paths']
            if len(paths) < entry['minimum']:
                raise ValueError(f'{host or socket.gethostname()} · {wwid} · '
                                 f'경로 {len(paths)}/{entry["minimum"]}개 · {paths}')
    applied = {host: on_host(host, 'apply', policy) for host in hosts}
    if rescan:
        for host in hosts:
            on_host(host, 'rescan', policy)
        return protect_luns(devices, hosts)
    for host in hosts:
        checked = on_host(host, 'verify', policy)
        for wwid, entry in checked.items():
            if entry['paths'] != applied[host][wwid]['paths']:
                raise ValueError(f'{host or socket.gethostname()} · {wwid}: 검증 중 SCSI 경로가 변경되었습니다.')
            entry['previous_modes'] = applied[host][wwid]['previous_modes']
        applied[host] = checked
    return applied


def protect_disks(disks, hosts):
    return protect_luns(selected_luns(disks, unique=True, whole=True), hosts)


def partition_path(disk, number=1):
    if disk.startswith('/dev/disk/by-id/dm-uuid-mpath-'):
        return disk.replace('/dm-uuid-mpath-', f'/dm-uuid-part{number}-mpath-', 1)
    if disk.startswith('/dev/disk/by-id/'):
        return f'{disk}-part{number}'
    return f'{disk}{"p" if disk[-1].isdigit() else ""}{number}'


def main():
    if sys.argv[1:] == ['boot']:
        result = boot()
    elif len(sys.argv) == 3 and sys.argv[1] == 'forget':
        result = forget_local(sys.argv[2])
    elif len(sys.argv) == 2 and sys.argv[1] in ('registered', 'scan', 'check'):
        result = local_action(sys.argv[1], None)
    else:
        action, = sys.argv[1:]
        result = local_action(action, json.load(sys.stdin))
    print(json.dumps(result))


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, ET.ParseError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
