#!/usr/bin/python3
"""WWID-scoped SCSI zeroing policy for GFS2 management and Pacemaker startup."""
from contextlib import contextmanager
import errno
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from gfs_devices import lvm_rows, output

SYS = Path('/sys')
RULES = Path('/etc/udev/rules.d/98-ablestack-gfs-zeroing.rules')
LEGACY_RULES = Path('/etc/udev/rules.d/99-ablestack-gfs-writesame.rules')
LOCK = Path('/run/lock/ablestack-gfs-writesame.lock')
JOURNAL = Path('/var/lib/ablestack/gfs-writesame-transaction.json')
UDEV_HELPER = '/usr/share/cockpit/ablestack/python/common/gfs_writesame.py'
HEADER = '# ABLESTACK GFS2 writesame '
WRITE_SAME = 'writesame'
WRITE_SAME_UNMAP = 'writesame_16_unmap'
MODES = {WRITE_SAME, WRITE_SAME_UNMAP}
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


def device_rules(wwid, mode, *, legacy=False):
    scsi_guard = block_guard = ''
    if mode == WRITE_SAME_UNMAP and not legacy:
        check = f'/usr/bin/python3 -B {UDEV_HELPER} fc-unmap-supported'
        scsi_guard = f"PROGRAM==\"{check} scsi %k '{wwid}'\", "
        block_guard = f"PROGRAM==\"{check} block %k '{wwid}'\", "
    block_action = 'change' if legacy else 'add|change'
    return (
        f'ACTION=="add|change", SUBSYSTEM=="scsi_disk", ATTRS{{wwid}}=="{wwid}", '
        f'{scsi_guard}ATTR{{zeroing_mode}}="{mode}"',
        f'ACTION=="{block_action}", SUBSYSTEM=="block", ENV{{DEVTYPE}}=="disk", SUBSYSTEMS=="scsi", '
        f'ATTRS{{wwid}}=="{wwid}", {block_guard}ATTR{{device/scsi_disk/*/zeroing_mode}}="{mode}"',
    )


def rule_contents(policy):
    lines = [HEADER + json.dumps(policy, sort_keys=True)]
    for wwid, entry in sorted(policy.items()):
        lines.extend(device_rules(wwid, entry['mode']))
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
    if policy and all('mode' not in entry for entry in policy.values()):
        # The old header did not contain the mode. Read only the exact old rule
        # format, including installations that changed the mode in the field.
        lines = contents.splitlines()
        migrated = {}
        for index, (wwid, entry) in enumerate(sorted(policy.items())):
            rule_pair = lines[1 + 2 * index:3 + 2 * index]
            mode = next((mode for mode in MODES if tuple(rule_pair) == device_rules(wwid, mode, legacy=True)), None)
            if not mode:
                break
            migrated[wwid] = dict(entry, mode=mode)
        if len(migrated) == len(policy) and len(lines) == 1 + 2 * len(policy):
            return migrated
    if any('mode' not in entry for entry in policy.values()) or contents != rule_contents(policy):
        raise ValueError(f'{RULES}: WWID 정책과 udev 규칙이 일치하지 않습니다.')
    return policy


def validate_policy(policy):
    if not isinstance(policy, dict):
        raise ValueError('잘못된 GFS2 WWID 정책입니다.')
    for wwid, entry in policy.items():
        if (not WWID.fullmatch(wwid) or not isinstance(entry, dict) or
                not isinstance(entry.get('map'), str) or (entry['map'] and not MAP_ID.fullmatch(entry['map'])) or
                type(entry.get('minimum')) is not int or entry['minimum'] < 1 or
                ('mode' in entry and entry['mode'] not in (WRITE_SAME, WRITE_SAME_UNMAP))):
            raise ValueError(f'{wwid}: 잘못된 GFS2 WWID 정책입니다.')


def sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, contents, mode):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', errors='surrogateescape',
                                     dir=path.parent, delete=False) as temp:
        scratch = Path(temp.name)
        try:
            os.fchmod(temp.fileno(), mode)
            temp.write(contents)
            temp.flush()
            os.fsync(temp.fileno())
            scratch.replace(path)
            sync_parent(path)
        finally:
            scratch.unlink(missing_ok=True)


def rule_file(path):
    if path.is_symlink():
        raise ValueError(f'{path}: udev 규칙이 심볼릭 링크입니다.')
    try:
        with path.open(encoding='utf-8', errors='surrogateescape', newline='') as file:
            return {'text': file.read(), 'permissions': stat.S_IMODE(os.fstat(file.fileno()).st_mode)}
    except FileNotFoundError:
        return None


def replace_rule_file(path, state, *, restore=False):
    changed = rule_file(path) != state
    if changed:
        if state is None:
            path.unlink()
            sync_parent(path)
        else:
            atomic_write(path, state['text'], state['permissions'])
    if state is not None and (changed or restore):
        output('restorecon', str(path))


def reload_rules():
    output('udevadm', 'control', '--reload-rules')
    output('udevadm', 'settle', '--timeout=30', timeout=40)


def legacy_without_targets(state, targets):
    if state is None:
        return None
    kept = []
    for line in state['text'].splitlines(keepends=True):
        stripped = line.strip()
        if not stripped.startswith('#') and re.search(r'ATTR\{[^}]*zeroing_mode\}\s*:?=', stripped):
            wwid = re.search(r'ATTRS\{wwid\}\s*==\s*"([^"]+)"', stripped)
            if wwid is None or not WWID.fullmatch(wwid[1]):
                raise ValueError(f'{LEGACY_RULES}: 대상 WWID 범위를 확인할 수 없는 zeroing 규칙이 있습니다.')
            if wwid[1] in targets:
                # Remove only rules made up of the legacy matches and zeroing assignment.
                tokens = r'\s*,\s*'.join((
                    r'ACTION\s*==\s*"(?:add\|change|change\|add|change|add)"',
                    r'(?:SUBSYSTEM\s*==\s*"scsi_disk"|SUBSYSTEM\s*==\s*"block"\s*,\s*'
                    r'ENV\{DEVTYPE\}\s*==\s*"disk"\s*,\s*SUBSYSTEMS\s*==\s*"scsi")',
                    r'ATTRS\{wwid\}\s*==\s*"' + re.escape(wwid[1]) + '"',
                    r'ATTR\{(?:device/scsi_disk/\*/)?zeroing_mode\}\s*:?=\s*"(?:writesame|writesame_16_unmap)"',
                ))
                if not re.fullmatch(tokens, stripped):
                    raise ValueError(f'{LEGACY_RULES} · {wwid[1]}: 알 수 없는 기존 zeroing 규칙입니다.')
                continue
        kept.append(line)
    return dict(state, text=''.join(kept))


def scsi_paths(policy):
    paths = {wwid: {} for wwid in policy}
    for disk in sorted((SYS / 'class/scsi_disk').glob('*')):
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


def fc_path(hctl):
    return (SYS / 'class/fc_host' / ('host' + hctl.split(':')[0])).is_dir()


def checked_path(wwid, hctl, name):
    disk = SYS / 'class/scsi_disk' / hctl
    device = disk / 'device'
    block = device / 'block' / name
    if not block.exists() or usb_backed(device) or attribute(device / 'wwid') != wwid:
        raise ValueError('SCSI 경로 또는 WWID가 변경되었습니다.')
    return disk, block


def vpd_b2(device, name):
    try:
        return (device / 'vpd_pgb2').read_bytes()
    except FileNotFoundError:
        # Some supported kernels do not cache page B2 in sysfs.
        try:
            result = subprocess.run(['/usr/bin/sg_vpd', '--page=0xb2', '--raw', '/dev/' + name],
                                    capture_output=True, check=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f'VPD 0xb2 조회 실패 · {error}') from None
        return result.stdout


def fc_unmap_limit(hctl, block):
    if not fc_path(hctl):
        raise ValueError('FC 전송 경로가 아닙니다.')
    limit = attribute(block / 'queue/write_zeroes_max_bytes')
    if not limit.isdecimal() or int(limit) == 0:
        raise ValueError(f'write_zeroes_max_bytes={limit or "없음"}')
    page = vpd_b2(block.parent.parent, block.name)
    if len(page) < 8 or page[1] != 0xb2 or not 4 <= int.from_bytes(page[2:4], 'big') <= len(page) - 4:
        raise ValueError('잘못된 VPD 0xb2 데이터입니다.')
    lbpws = bool(page[5] & 0x40)
    lbprz = (page[5] >> 2) & 0b111
    if not lbpws or lbprz != 1:
        raise ValueError(f'VPD 0xb2 LBPWS={int(lbpws)}, LBPRZ={lbprz}')
    return int(limit)


def udev_support(kind, name, wwid):
    if not WWID.fullmatch(wwid):
        raise ValueError('udev WWID를 확인하지 못했습니다.')
    if kind == 'scsi' and HCTL.fullmatch(name):
        hctl = name
        blocks = list((SYS / 'class/scsi_disk' / hctl / 'device/block').glob('*'))
        if len(blocks) != 1:
            raise ValueError(f'{hctl}: SCSI 블록 경로를 확인하지 못했습니다.')
        name = blocks[0].name
    elif kind == 'block' and re.fullmatch(r'sd[a-z]+', name):
        hctl = (SYS / 'class/block' / name / 'device').resolve().name
        if not HCTL.fullmatch(hctl):
            raise ValueError(f'{name}: SCSI HCTL을 확인하지 못했습니다.')
    else:
        raise ValueError('잘못된 udev SCSI 경로입니다.')
    disk, block = checked_path(wwid, hctl, name)
    if attribute(disk / 'device/state') != 'running':
        raise ValueError(f'{hctl}: SCSI 경로가 running 상태가 아닙니다.')
    fc_unmap_limit(hctl, block)


def inspect_paths(found, policy, *, select=False, write=False, verify=False):
    """Check the physical paths and return their actual modes and capabilities."""
    for wwid, item in found.items():
        target = policy[wwid].get('mode')
        if select:
            transports = {fc_path(hctl) for hctl in item['paths']}
            if len(transports) != 1:
                raise ValueError(f'{wwid}: FC 경로와 다른 전송 경로가 혼재합니다 · {item["paths"]}')
            target = WRITE_SAME_UNMAP if True in transports else WRITE_SAME
            if policy[wwid].get('mode') == WRITE_SAME_UNMAP and target != WRITE_SAME_UNMAP:
                raise ValueError(f'{wwid}: 등록된 FC LUN의 FC 경로를 확인하지 못했습니다.')
        item['mode'] = target
        item['current_modes'] = {}
        item['write_zeroes_max_bytes'] = {}
        item['path_states'] = {}
        item['provisioning_modes'] = {}
        for hctl, name in item['paths'].items():
            actual = 'unknown'
            try:
                disk, block = checked_path(wwid, hctl, name)
                value = disk / 'zeroing_mode'
                actual = value.read_text().strip()
                if not re.fullmatch(r'[a-z0-9_]+', actual):
                    raise ValueError('현재 모드를 확인하지 못했습니다.')
                item['path_states'][hctl] = attribute(disk / 'device/state')
                item['provisioning_modes'][hctl] = attribute(disk / 'provisioning_mode')
                if target == WRITE_SAME_UNMAP:
                    if item['path_states'][hctl] != 'running':
                        raise ValueError(f'SCSI 경로 상태={item["path_states"][hctl] or "없음"}')
                    item['write_zeroes_max_bytes'][hctl] = fc_unmap_limit(hctl, block)
                if write and actual != target:
                    value.write_text(target + '\n')
                    actual = value.read_text().strip()
                if (write or verify) and actual != target:
                    raise ValueError('커널에 목표 모드가 적용되지 않았습니다.')
                item['current_modes'][hctl] = actual
            except (OSError, ValueError) as error:
                raise ValueError(f'{wwid} · {hctl} /dev/{name} · 현재 {actual} · 목표 {target} · {error}') from None
    return found


def merge_policy(stored, requested):
    result = dict(stored)
    for wwid, entry in requested.items():
        previous = stored.get(wwid, entry)
        result[wwid] = dict(entry, minimum=max(previous['minimum'], entry['minimum']))
    return result


@contextmanager
def policy_lock():
    with LOCK.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def pending_transaction(transaction=None):
    try:
        state = json.loads(JOURNAL.read_text())
    except FileNotFoundError:
        return None
    if state['id'] != transaction:
        raise ValueError(f'완료되지 않은 writesame 작업 {state["id"]} · {JOURNAL}')
    return state


def record_transaction(state):
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(JOURNAL, json.dumps(state) + '\n', 0o600)


def clear_transaction():
    JOURNAL.unlink()
    sync_parent(JOURNAL)


def write_policy(policy, previous):
    replace_rule_file(RULES, {'text': rule_contents(policy),
                              'permissions': previous['permissions'] if previous else 0o644})


def stage_local(transaction, requested):
    with policy_lock():
        pending_transaction()
        saved = load_policy()
        merged = merge_policy(saved, requested)
        selected = {wwid: merged[wwid] for wwid in requested}
        found = inspect_paths(inventory(selected), selected, select=True)
        for wwid, entry in found.items():
            if entry['mode'] != selected[wwid]['mode']:
                raise ValueError(f'{wwid}: FC 경로 또는 목표 모드가 사전검증 이후 변경되었습니다.')
        rules = [rule_file(RULES), rule_file(LEGACY_RULES)]
        legacy = legacy_without_targets(rules[1], selected)
        record_transaction({'id': transaction, 'rules': rules, 'legacy': legacy, 'merged': merged,
                            'selected': selected, 'paths': found, 'rules_started': False, 'applied': False})


def apply_local(transaction, *, rescan=False):
    with policy_lock():
        state = pending_transaction(transaction)
        if state is None:
            raise ValueError(f'{transaction}: writesame 복원 상태가 없습니다.')
        selected = state['selected']
        if [rule_file(RULES), rule_file(LEGACY_RULES)] != state['rules']:
            raise ValueError('udev 규칙이 사전검증 이후 변경되었습니다.')
        if rescan:
            rescan_local(selected)
        found = inventory(selected)
        for wwid, item in found.items():
            if item['paths'] != state['paths'][wwid]['paths']:
                raise ValueError(f'{wwid}: SCSI 경로가 사전검증 이후 변경되었습니다 · {item["paths"]}')
        inspect_paths(found, selected)
        state['rules_started'] = True
        record_transaction(state)
        write_policy(state['merged'], state['rules'][0])
        replace_rule_file(LEGACY_RULES, state['legacy'])
        reload_rules()
        inspect_paths(found, selected, write=True)
        state['applied'] = True
        record_transaction(state)


def rollback_local(transaction):
    with policy_lock():
        state = pending_transaction(transaction)
        if state is None:
            return
        failures = []
        if state['rules_started']:
            for path, original in zip((RULES, LEGACY_RULES), state['rules']):
                try:
                    replace_rule_file(path, original, restore=True)
                except (OSError, ValueError) as error:
                    failures.append(f'{path} · {error}')
            try:
                reload_rules()
                for path, original in zip((RULES, LEGACY_RULES), state['rules']):
                    if rule_file(path) != original:
                        failures.append(f'{path} · 규칙 파일 복원을 확인하지 못했습니다.')
            except (OSError, ValueError) as error:
                failures.append(f'udev · {error}')
        for wwid, item in state['paths'].items():
            for hctl, name in item['paths'].items():
                original = item['current_modes'][hctl]
                try:
                    disk, _ = checked_path(wwid, hctl, name)
                    value = disk / 'zeroing_mode'
                    if attribute(value) != original:
                        value.write_text(original + '\n')
                    if value.read_text().strip() != original:
                        raise ValueError(f'zeroing_mode 복원 실패 · 목표 {original}')
                except (OSError, ValueError) as error:
                    failures.append(f'{wwid} · {hctl} /dev/{name} · {error}')
        if failures:
            raise ValueError(f'{transaction}: writesame 복원 미완료 · ' + ' | '.join(failures))
        clear_transaction()


def finish_local(transaction):
    with policy_lock():
        state = pending_transaction(transaction)
        if state is not None:
            if not state['applied']:
                raise ValueError(f'{transaction}: 적용이 완료되지 않았습니다.')
            clear_transaction()


def verify_local(policy):
    if not policy:
        return {}
    registered = load_policy()
    for wwid, entry in policy.items():
        saved = registered.get(wwid)
        if (not saved or saved['map'] != entry['map'] or saved['mode'] != entry['mode'] or
                saved['minimum'] < entry['minimum']):
            raise ValueError(f'{wwid}: 이 LUN의 영구 udev 정책이 누락되었거나 일치하지 않습니다.')
    selected = {wwid: registered[wwid] for wwid in policy}
    return inspect_paths(inventory(selected), selected, verify=True)


def verify_transaction(transaction):
    with policy_lock():
        state = pending_transaction(transaction)
        if not state or not state['applied']:
            raise ValueError(f'{transaction}: 적용이 완료되지 않았습니다.')
        original = state['paths']
        observed = verify_local(state['selected'])
        if rule_file(LEGACY_RULES) != state['legacy']:
            raise ValueError(f'{LEGACY_RULES}: 이관된 규칙을 확인하지 못했습니다.')
        for wwid, item in observed.items():
            if item['paths'] != original[wwid]['paths']:
                raise ValueError(f'{wwid}: 검증 중 SCSI 경로가 변경되었습니다 · {item["paths"]}')
            item['previous_modes'] = original[wwid]['current_modes']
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
    with policy_lock():
        pending_transaction()
        discover_local()
    return reapply_registered()


def reapply_registered():
    return reapply_local(allow_missing=False)


def reapply_local(*, allow_missing):
    with policy_lock():
        pending_transaction()
        policy = load_policy()
        if not policy:
            return {}
        # Pacemaker may start with missing paths. The guarded udev rules
        # handle returned paths and the next strict check verifies the map.
        found = ({wwid: {'paths': paths} for wwid, paths in scsi_paths(policy).items()}
                 if allow_missing else inventory(policy))
        snapshot = inspect_paths(found, policy)
        if all(before == item['mode'] for item in snapshot.values() for before in item['current_modes'].values()):
            return snapshot
        transaction = uuid.uuid4().hex
        record_transaction({'id': transaction, 'paths': snapshot,
                            'rules_started': False, 'applied': False})
        try:
            result = inspect_paths({wwid: dict(item) for wwid, item in snapshot.items()}, policy, write=True)
        except (OSError, ValueError, KeyboardInterrupt) as error:
            # Restore after releasing the existing lock.
            apply_error = error
        else:
            clear_transaction()
            return result
    try:
        rollback_local(transaction)
    except (OSError, ValueError) as error:
        raise ValueError(f'{apply_error} · 복원 실패 · {error}') from None
    raise apply_error


def forget_local(wwid):
    if not WWID.fullmatch(wwid):
        raise ValueError(f'{wwid}: 잘못된 SCSI WWID입니다.')
    with policy_lock():
        pending_transaction()
        policy = load_policy()
        if wwid in policy:
            del policy[wwid]
            write_policy(policy, rule_file(RULES))
            reload_rules()
    return policy


def boot():
    with policy_lock():
        pending_transaction()
        if not load_policy():
            return {}
    deadline = time.monotonic() + 55
    while True:
        try:
            output('udevadm', 'settle', '--timeout=5', timeout=8)
            return reapply_local(allow_missing=True)
        except (OSError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


def local_action(action, payload):
    if action == 'mounted':
        return cluster_luns(payload)
    if action == 'discover':
        with policy_lock():
            pending_transaction()
            return discover_local()
    if action == 'scan':
        return scan_local()
    if action == 'registered':
        return reapply_registered()
    if action == 'check':
        with policy_lock():
            pending_transaction()
            return verify_local(load_policy())
    if action == 'probe':
        validate_policy(payload)
        with policy_lock():
            pending_transaction()
            saved = load_policy()
            merged = merge_policy(saved, payload)
            selected = {wwid: merged[wwid] for wwid in payload}
            # Read a previously accelerated policy as an additional safety check.
            for wwid, entry in selected.items():
                if wwid in saved:
                    entry['mode'] = saved[wwid]['mode']
            return inspect_paths(inventory(selected), selected, select=True)
    transaction = payload.get('transaction') if isinstance(payload, dict) else None
    if not isinstance(transaction, str) or not re.fullmatch(r'[0-9a-f]{32}', transaction):
        raise ValueError('잘못된 writesame 작업 ID입니다.')
    if action == 'stage':
        requested = payload['policy']
        validate_policy(requested)
        if any('mode' not in entry for entry in requested.values()):
            raise ValueError('WWID의 목표 모드가 누락되었습니다.')
        return stage_local(transaction, requested)
    if action == 'apply':
        return apply_local(transaction, rescan=payload.get('rescan') is True)
    if action == 'verify':
        return verify_transaction(transaction)
    if action == 'rollback':
        return rollback_local(transaction)
    if action == 'finalize':
        return finish_local(transaction)
    raise ValueError(f'지원하지 않는 writesame 작업입니다. {action}')


def on_host(host, action, payload=None):
    try:
        hostname = socket.gethostname()
        if not host or host in (hostname, hostname.split('.')[0]):
            return local_action(action, payload)
        sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
        from client import Client

        result = Client().execute(host, ['python3', str(Path(__file__).resolve()), action],
                                  stdin=json.dumps(payload).encode(), timeout=300)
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
            mode = luns[wwid]['mode']
            if entry.setdefault('mode', mode) != mode:
                raise ValueError(f'{host or socket.gethostname()} · {wwid}: 호스트별 목표 모드가 다릅니다 · '
                                 f'{mode} / {entry["mode"]} · {paths}')
    transaction = uuid.uuid4().hex
    token = {'transaction': transaction}
    staged = []
    try:
        for host in hosts:
            # A lost reply may follow a successful stage on the remote host.
            staged.append(host)
            on_host(host, 'stage', dict(token, policy=policy))
        for host in hosts:
            on_host(host, 'apply', dict(token, rescan=rescan))
        checked = {host: on_host(host, 'verify', token) for host in hosts}
    except (OSError, ValueError, KeyboardInterrupt) as error:
        failures = []
        for host in reversed(staged):
            try:
                on_host(host, 'rollback', token)
            except (OSError, ValueError) as rollback_error:
                failures.append(str(rollback_error))
        if failures:
            raise ValueError(f'{error} · 작업 {transaction} 복원 미완료 · ' + ' | '.join(failures)) from None
        raise ValueError(f'{error} · 작업 {transaction} 변경 전 상태 복원 확인') from None

    failures = []
    for host in hosts:
        try:
            on_host(host, 'finalize', token)
        except (OSError, ValueError) as error:
            failures.append(str(error))
    if failures:
        raise ValueError(f'전 호스트 적용·검증 완료 · 작업 {transaction} 정리 미완료 · ' + ' | '.join(failures))
    return checked


def protect_disks(disks, hosts):
    return protect_luns(selected_luns(disks, unique=True, whole=True), hosts)


def partition_path(disk, number=1):
    if disk.startswith('/dev/disk/by-id/dm-uuid-mpath-'):
        return disk.replace('/dm-uuid-mpath-', f'/dm-uuid-part{number}-mpath-', 1)
    if disk.startswith('/dev/disk/by-id/'):
        return f'{disk}-part{number}'
    return f'{disk}{"p" if disk[-1].isdigit() else ""}{number}'


def main():
    if len(sys.argv) == 5 and sys.argv[1] == 'fc-unmap-supported':
        udev_support(*sys.argv[2:])
        return
    if sys.argv[1:] == ['boot']:
        result = boot()
    elif len(sys.argv) == 3 and sys.argv[1] == 'forget':
        result = forget_local(sys.argv[2])
    elif len(sys.argv) == 2 and sys.argv[1] in ('registered', 'scan', 'check'):
        result = local_action(sys.argv[1], None)
    elif len(sys.argv) == 3 and sys.argv[1] in ('rollback', 'verify', 'finalize'):
        result = local_action(sys.argv[1], {'transaction': sys.argv[2]})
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
