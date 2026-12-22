"""Decide whether existing LVM metadata on external LUNs may be removed."""
import json
from collections import defaultdict
from pathlib import Path
import xml.etree.ElementTree as ET

from disk_initialize import real
from gfs_devices import output

PV_FIELDS = 'pv_name,pv_uuid,vg_name,vg_uuid,pv_count,vg_missing_pv_count,vg_seqno'


def configured_storage(vm_sources):
    sources = set(vm_sources)
    sources.update(output('findmnt', '--fstab', '--noheadings', '--raw', '--output', 'SOURCE').splitlines())
    groups = set()
    if Path('/etc/corosync/corosync.conf').is_file() or Path('/var/lib/pacemaker/cib/cib.xml').is_file():
        root = ET.fromstring(output('cibadmin', '--query', '--scope', 'resources'))
        for resource in root.findall('.//primitive'):
            fields = {pair.get('name'): pair.get('value', '') for pair in resource.findall('./instance_attributes/nvpair')}
            groups.update(fields[key] for key in ('vgname', 'volgrpname') if fields.get(key))
            if fields.get('device'):
                sources.add(fields['device'])
            if resource.get('type') == 'VirtualDomain' and fields.get('config'):
                domain = ET.parse(fields['config'])
                for disk_source in domain.findall('.//devices/disk//source'):
                    sources.update(path for key in ('dev', 'file') if (path := disk_source.get(key, '')).startswith('/dev/'))
    return {real(path) if path.startswith('/dev/') else path for path in sources}, groups


def apply_lvm_policy(disks, vm_sources):
    by_device = defaultdict(list)
    for row in disks:
        for path, uuid in row['lvm_devices'].items():
            by_device[path].append((row, uuid))
    if not by_device:
        return

    try:
        sources, configured_groups = configured_storage(vm_sources)
        data = output('pvs', '--readonly', '--foreign', '--shared', '--config', 'devices { use_devicesfile=0 }',
                      '--reportformat', 'json', '-o', PV_FIELDS)
        active = output('dmsetup', 'info', '--columns', '--noheadings', '--options', 'uuid').split()
        pvs = [{key: value.strip() for key, value in pv.items()}
               for section in json.loads(data)['report'] for pv in section.get('pv', [])]
    except (OSError, ValueError, ET.ParseError):
        for matches in by_device.values():
            for row, _ in matches:
                if not row['erase_reason']:
                    row['erase_reason'] = 'LVM 사용 상태를 확인할 수 없습니다.'
        return

    by_group = defaultdict(list)
    for pv in pvs:
        key = pv['vg_uuid'] or pv['pv_uuid']
        by_group[key].append((real(pv['pv_name']), pv))
    checked = set()
    for records in by_group.values():
        group = records[0][1]
        targets = [(row, uuid, path, pv) for path, pv in records for row, uuid in by_device.get(path, [])]
        if not targets:
            continue
        vg_name, vg_uuid = group['vg_name'], group['vg_uuid']
        paths = sorted({row['id'] for row, _, _, _ in targets})
        checked.update(path for _, _, path, _ in targets)
        reason = ''
        if (len(targets) != len(records) or len({pv['pv_uuid'] for _, pv in records}) != len(records)
                or any(not uuid or uuid != pv['pv_uuid'] or row['erase_reason'] for row, uuid, _, pv in targets)):
            reason = '볼륨 그룹의 PV 전체를 초기화 가능한 공유 LUN으로 확인할 수 없습니다.'
        elif any(path in sources for path, _ in records) or vg_name in configured_groups:
            reason = '가상머신, 마운트 또는 Pacemaker에 등록된 LVM입니다.'
        elif vg_uuid:
            dm_prefix = 'LVM-' + vg_uuid.replace('-', '')
            mapper_prefix = '/dev/mapper/' + vg_name.replace('-', '--') + '-'
            if any(uuid.startswith(dm_prefix) for uuid in active):
                reason = '활성 논리 볼륨이 있는 LVM 볼륨 그룹입니다.'
            elif any(path.startswith((f'/dev/{vg_name}/', mapper_prefix)) for path in sources):
                reason = '가상머신, 영구 마운트 또는 Pacemaker에 등록된 LVM입니다.'
            elif any(pv['pv_count'] != str(len(records)) or pv['vg_missing_pv_count'] != '0' for _, pv in records):
                reason = '볼륨 그룹 전체가 확인되지 않거나 누락된 PV가 있습니다.'
        elif vg_name:
            reason = '볼륨 그룹의 UUID를 확인할 수 없습니다.'
        for row, _, _, _ in targets:
            if reason:
                row['erase_reason'] = row['erase_reason'] or reason
            else:
                row['required_paths'] = sorted(set(row['required_paths']) | set(paths))
                row['lvm_groups'].append((vg_name, vg_uuid, group['vg_seqno'], sorted(pv['pv_uuid'] for _, pv in records)))

    for path in by_device.keys() - checked:
        for row, _ in by_device[path]:
            row['erase_reason'] = row['erase_reason'] or '디스크의 LVM 정보와 PV 목록이 일치하지 않습니다.'
