"""Persist Cockpit's manual maintenance intent in the managed Ceph cluster."""

import json
import subprocess

UI_MAINTENANCE_KEY = 'ablestack/cockpit/storage-maintenance'
MAINTENANCE_FLAGS = {'noout', 'nobackfill', 'norecover'}


def set_ui_maintenance(adapter, active):
    try:
        adapter.command(['ceph', 'config-key', 'set', UI_MAINTENANCE_KEY, str(active).lower()], timeout=10)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise RuntimeError('Ceph 플래그는 변경했지만 Cockpit 유지보수 모드 상태를 저장하지 못했습니다.') from error


def ui_maintenance_active(adapter):
    try:
        value = adapter.command(['ceph', 'config-key', 'get', UI_MAINTENANCE_KEY], timeout=5, record=False)
        if value.strip() != 'true':
            return False
        output = adapter.command(['ceph', 'osd', 'dump', '-f', 'json'], timeout=10, record=False)
        osd_map = json.loads(output)
        return isinstance(osd_map, dict) and MAINTENANCE_FLAGS <= {
            flag.strip() for flag in str(osd_map.get('flags', '')).split(',')
        }
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return False
