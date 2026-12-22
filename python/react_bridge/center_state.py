"""Read VM deployment evidence without modifying the saved completion flags."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import socket
import subprocess

from guest_ssh import scvm_id


UNKNOWN = 'unknown'
MISSING = 'not deployed'
QUERY_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)
GLUE_TYPES = {'ablestack-hci', 'ablestack-hci-filesystem'}
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
CCVM_ID = '/etc/ablestack/ccvm-deployment-id'
CCVM_COMPLETE = '/etc/ablestack/ccvm-configured-id'

CHECK_FRESH_SCVM = '''
from pathlib import Path
import re
ready = Path('/var/lib/cloud/instance/boot-finished').is_file()
configs = list(Path('/etc/ceph').glob('*.conf'))
configs += list(Path('/etc/ceph').glob('ceph.conf_'))
data = Path('/var/lib/ceph')
daemons = any(re.fullmatch(r'[0-9a-f-]{36}', p.name) for p in data.glob('*'))
print('yes' if ready and not configs and not daemons else 'no')
'''

CHECK_READY_SCVM = '''
from pathlib import Path
print('yes' if Path('/var/lib/cloud/instance/boot-finished').is_file() else 'no')
'''

CHECK_CCVM = f'''
from pathlib import Path
import json
import subprocess
def saved(filename):
    try:
        return Path(filename).read_text().strip()
    except FileNotFoundError:
        return ''
identity = saved({CCVM_ID!r})
configured = saved({CCVM_COMPLETE!r})
ready = Path('/var/lib/cloud/instance/boot-finished').is_file()
bootstrap_pending = Path('/root/bootstrap.sh').is_file()
legacy_pending = False
if not identity and not configured and ready and bootstrap_pending:
    mold = subprocess.run(['systemctl', 'is-enabled', 'mold.service'], capture_output=True, text=True, timeout=3)
    legacy_pending = mold.stdout.strip() == 'disabled'
print(json.dumps({{'identity': identity or saved('/etc/machine-id'),
                  'fresh': ready and bootstrap_pending and not configured and (bool(identity) or legacy_pending)}}))
'''


def host_target(host):
    hostname = socket.gethostname()
    return None if host.split('.', 1)[0] == hostname.split('.', 1)[0] else host


def vm_query(a, kind, host=None):
    try:
        target = host_target(host) if host else None
        return a.vm_state(kind, target=target) if target else a.vm_state(kind)
    except QUERY_ERRORS:
        return UNKNOWN


def vm_inventory(a, profile, kind):
    hosts = [row['hostname'] for row in profile.get('hosts', [])]
    if not hosts:
        return {socket.gethostname(): vm_query(a, kind)}
    with ThreadPoolExecutor(max_workers=min(8, len(hosts))) as executor:
        return dict(zip(hosts, executor.map(lambda host: vm_query(a, kind, host), hosts)))


def local_vm(inventory):
    return next((state for host, state in inventory.items() if host_target(host) is None), UNKNOWN)


def scvm_guests_match(a, profile, inventory, check):
    rows = profile.get('hosts', [])
    if not rows or set(inventory.values()) != {'running'}:
        return False

    def fresh(row):
        try:
            return a.command(['python3', '-c', check], target=scvm_id(row), timeout=5,
                             record=False).strip() == 'yes'
        except QUERY_ERRORS + (KeyError, TypeError):
            return False

    with ThreadPoolExecutor(max_workers=min(8, len(rows))) as executor:
        return all(executor.map(fresh, rows))


def fresh_scvms(a, profile, inventory):
    return scvm_guests_match(a, profile, inventory, CHECK_FRESH_SCVM)


def ready_scvms(a, profile, inventory):
    return scvm_guests_match(a, profile, inventory, CHECK_READY_SCVM)


def ccvm_evidence(a):
    try:
        result = json.loads(a.command(['python3', '-c', CHECK_CCVM], target='ccvm-mngt', timeout=5, record=False))
    except QUERY_ERRORS:
        return {}
    return result if isinstance(result, dict) else {}


def fresh_ccvm(evidence, previous_id):
    return evidence.get('fresh') is True and bool(evidence.get('identity')) and evidence['identity'] != previous_id
