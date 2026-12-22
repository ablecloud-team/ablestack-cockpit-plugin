"""Join an existing Cube cluster without rebuilding its CCVM or storage."""
import ipaddress
import json
from pathlib import Path
import re
import socket
import time
import xml.etree.ElementTree as ET

from guest_ssh import sync_known_hosts
from cloud_center import cloud_center
from operations import checked, flag
from progress import emit, run
from subprocess import TimeoutExpired


AGENT_DIR = '/usr/libexec/ablestack/node-agent'
NETWORK_ERROR = '호스트 클러스터 관리 네트워크가 구성되지 않았습니다.'
SUPPORTED_TYPES = ('ablestack-hci', 'ablestack-vm')
PLUGIN = '/usr/share/cockpit/ablestack'
GFS_MOUNT = '/mnt/glue-gfs'


def ipv4(address):
    parsed = ipaddress.IPv4Address(address)
    if parsed.is_unspecified or parsed.is_loopback or parsed.is_link_local or parsed.is_multicast:
        raise ValueError('사용 가능한 IPv4 주소를 입력해 주세요.')
    return str(parsed)


def node_name(value):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', value):
        raise ValueError('호스트 이름을 확인해 주세요.')
    return value


def management_network(a, cluster, row, previous):
    try:
        addresses = [ipv4(value) for value in cluster['pcsCluster'].values()
                     if value and value not in (row.get('ablecube'), row.get('ablecubePn'))]
        if not addresses or len(set(addresses)) != len(addresses):
            raise ValueError('기존 cluster.json의 PCS 주소를 확인해 주세요.')
        choices = [field for field in ('ablecube', 'ablecubePn')
                   if set(addresses) <= {item.get(field) for item in previous}]
        if len(choices) != 1:
            raise ValueError('기존 PCS 주소에 대응하는 호스트 네트워크를 찾을 수 없습니다.')
        address = ipv4(row[choices[0]])
        interfaces = json.loads(a.command(['ip', '-j', '-4', 'address', 'show'], timeout=10))
        assigned = {entry['local'] for interface in interfaces if 'UP' in interface.get('flags', [])
                    for entry in interface.get('addr_info', []) if entry.get('scope') == 'global'}
        if address not in assigned or row['ablecube'] not in assigned:
            raise ValueError('현재 호스트에 관리 IP와 PCS IP가 필요합니다. PCS IP ' + address)
        for peer in addresses:
            try:
                a.command(['ping', '-I', address, '-c', '1', '-W', '3', peer], timeout=5, record=False)
            except (OSError, RuntimeError, TimeoutError, TimeoutExpired) as error:
                raise ValueError(address + '에서 ' + peer + '로 통신할 수 없습니다.') from error
        return address
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, TimeoutExpired) as error:
        message = NETWORK_ERROR + ' ' + str(error)
        emit(a, message)
        raise ValueError(message) from error


def command_json(a, argv, value, **kwargs):
    return a.command(argv, stdin=json.dumps(value).encode(), **kwargs)


def verify_agents(a, nodes, new_name):
    probe = ['python3', '-c', 'import sys; sys.path.insert(0, ' + repr(AGENT_DIR) + '); '
             'from client import Client; c=Client(); [c.rpc(n, "health") for n in sys.argv[1:]]']
    a.command([*probe, *nodes], timeout=90)
    for node in nodes:
        a.command([*probe, new_name], target=node, timeout=15)


def wait_until(check, message, seconds=90):
    deadline = time.monotonic() + seconds
    last_error = None
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except (OSError, RuntimeError, TimeoutError, TimeoutExpired) as error:
            last_error = error
        time.sleep(3)
    raise RuntimeError(message + (' ' + str(last_error) if last_error else ''))


def pcs_xml(a, peer):
    return ET.fromstring(a.command(['pcs', 'status', 'xml'], target=peer, timeout=20, record=False))


def get_cib(a, peer):
    return ET.fromstring(a.command(['cibadmin', '--query', '--scope', 'configuration'],
                                   target=peer, timeout=20, record=False))


def nvpair(resource, name):
    return next((pair.get('value') for pair in resource.findall('./instance_attributes/nvpair')
                 if pair.get('name') == name), None)


def copy_ccvm(a, peer, cib, gfs, previous):
    from client import Client
    from node_setup import atomic_write
    from uuid import UUID

    source = GFS_MOUNT + '/ccvm.xml' if gfs else PLUGIN + '/tools/vmconfig/ccvm/ccvm.xml'
    resources = [item for item in cib.findall('./resources//primitive')
                 if item.get('type') == 'VirtualDomain' and nvpair(item, 'config') == source]
    if len(resources) != 1:
        raise RuntimeError('기존 PCS에서 클라우드센터 VM 리소스를 확인해 주세요.')
    resource = resources[0]
    domain = ET.fromstring(a.command(['cat', source], target=peer, record=False))
    status = pcs_xml(a, peer)
    running = status.find(f".//resources//resource[@id='{resource.get('id')}']/node")
    if running is None:
        raise RuntimeError('기존 클라우드센터 VM의 실행 노드를 확인해 주세요.')
    active = running.attrib['name']
    for bridge in {bridge.get('bridge') for bridge in domain.findall('./devices/interface/source')
                   if bridge.get('bridge')}:
        try:
            a.command(['ip', 'link', 'show', 'dev', bridge], timeout=10, record=False)
        except RuntimeError as error:
            raise ValueError('기존 클라우드센터 VM에 필요한 브리지를 구성해 주세요. ' + bridge) from error
    iso = '/var/lib/libvirt/images/ccvm-cloudinit.iso'
    if any(item.get('file') == iso for item in domain.findall('./devices/disk/source')):
        Client().download(active, iso, Path(iso))
        a.command(['restorecon', iso])
    for disk in domain.findall('./devices/disk'):
        element = disk.find('./auth/secret')
        if element is None:
            continue
        uuid = str(UUID(element.attrib['uuid']))
        secret = a.command(['virsh', 'secret-get-value', uuid], target=active, record=False).strip()
        definition = a.command(['virsh', 'secret-dumpxml', uuid], target=active, record=False)
        rbd = disk.find("./source[@protocol='rbd']")
        probe = None
        if rbd is not None:
            # The stock XML points to the local SCVM alias. A new host has no SCVM yet.
            for host in list(rbd.findall('host')):
                if host.get('name') == 'scvm':
                    port = host.get('port', '6789')
                    rbd.remove(host)
                    for row in previous:
                        ET.SubElement(rbd, 'host', name=ipv4(row['scvm']), port=port)
            monitors = [host.attrib['name'] + ':' + host.get('port', '6789') for host in rbd.findall('host')]
            probe = [disk.find('auth').attrib['username'], ','.join(monitors), rbd.attrib['name']]
        command_json(a, ['python3', '-c', INSTALL_SECRET], (uuid, definition, secret, probe), record=False)
    for description in domain.findall('./os/nvram'):
        source_file = description.find('source')
        filename = source_file.get('file') if source_file is not None else (description.text or '').strip()
        if filename and filename.startswith('/var/lib/libvirt/qemu/nvram/') and not Path(filename).exists():
            Path(filename).parent.mkdir(parents=True, exist_ok=True)
            Client().download(active, filename, Path(filename))
            a.command(['restorecon', filename])
    agent_files = ('/etc/cloudstack/agent/tpm.properties', '/etc/cloudstack/agent/uefi.properties')
    present = a.command(['python3', '-c', 'import os, sys; print("\\n".join(p for p in sys.argv[1:] if os.path.isfile(p)))',
                         *agent_files], target=active, record=False).splitlines()
    for filename in agent_files:
        if filename in present:
            Path(filename).parent.mkdir(parents=True, exist_ok=True)
            Client().download(active, filename, Path(filename))
            a.command(['restorecon', filename])
    if not gfs:
        local_xml = Path(source)
        local_xml.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(local_xml, ET.tostring(domain, encoding='utf-8'), 0o644)
        a.command(['restorecon', source])
        a.command(['virsh', 'domxml-to-native', 'qemu-argv', source], record=False)


INSTALL_SECRET = """import json, subprocess, sys, tempfile
uuid, xml, value, probe = json.load(sys.stdin)
if probe is not None:
    user, monitors, image = probe
    with tempfile.NamedTemporaryFile() as key:
        key.write(value.encode() + b'\\n')
        key.flush()
        process = subprocess.run(['rbd', '--id', user, '--mon-host', monitors, '--keyfile', key.name,
                                  'info', image], capture_output=True, timeout=25)
        if process.returncode:
            sys.exit('새 호스트에서 기존 클라우드센터 공유 RBD 이미지를 읽지 못했습니다.')
with tempfile.NamedTemporaryFile() as definition:
    definition.write(xml.encode())
    definition.flush()
    subprocess.run(['virsh', 'secret-define', definition.name], check=True, capture_output=True)
process = subprocess.run(['virsh', 'secret-set-value', uuid, '--base64', value], capture_output=True)
if process.returncode:
    sys.exit('기존 클라우드센터 VM의 libvirt 인증 정보를 적용하지 못했습니다.')
"""


def gfs_prepare(a, peer, cib, address, name, ipmi, node_count):
    clones = {item.get('id'): item for item in cib.findall('./resources/clone')}
    locking = clones.get('glue-locking-clone')
    if locking is None or not {'glue-dlm', 'glue-lvmlockd'} <= {item.get('id') for item in locking.findall('.//primitive')}:
        raise RuntimeError('기존 PCS의 GFS2 DLM 및 LVM 잠금 구성을 확인해 주세요.')
    filesystem, = [item for clone in clones.values() for item in clone.findall('.//primitive')
                   if item.get('type') == 'Filesystem' and nvpair(item, 'fstype') == 'gfs2'
                   and nvpair(item, 'directory') == GFS_MOUNT]
    disk = nvpair(filesystem, 'device')
    device = a.command(['lvs', '--noheadings', '-o', 'vg_name', disk], target=peer).strip()
    if not re.fullmatch(r'[A-Za-z0-9_.+-]+', device):
        raise ValueError('기존 GFS2 볼륨 그룹을 확인해 주세요.')
    pvs = ['pvs', '--noheadings', '--separator', ':', '-o', 'vg_name,pv_uuid,pv_name']
    report = a.command(pvs, target=peer).splitlines()
    volumes = {fields[1]: fields[2] for line in report
               if len(fields := [field.strip() for field in line.split(':')]) == 3 and fields[0] == device}
    if not volumes:
        raise RuntimeError('기존 GFS2 볼륨 그룹의 공유 디스크를 찾을 수 없습니다.')
    if any(path.startswith(('/dev/mapper/', '/dev/dm-')) for path in volumes.values()):
        a.command(['mpathconf', '--enable'])
        a.command(['systemctl', 'enable', '--now', 'multipathd'])
    a.command(['udevadm', 'settle'])
    a.command(['lvmconfig', '--validate', '--config', 'global { use_lvmlockd=1 }'])
    command_json(a, ['python3', '-c', PREPARE_LVM], sorted(volumes), timeout=90)
    fence_id = 'fence-' + name
    devices = {item.get('id'): item for item in cib.findall('./resources//primitive') if item.get('class') == 'stonith'}
    checked_ipmi = {'ip': ipv4(ipmi['ip']), 'user': ipmi['user'], 'password': ipmi['password']}
    if not checked_ipmi['user'] or not checked_ipmi['password']:
        raise ValueError('추가 호스트의 IPMI 계정 정보를 확인해 주세요.')
    for resource_id, resource in devices.items():
        target = (nvpair(resource, 'pcmk_host_list') or '').split()
        if address in target and resource_id != fence_id:
            raise ValueError('추가 호스트 주소에 기존 fencing 리소스가 있습니다. ' + resource_id)
    if fence_id in devices:
        existing = devices[fence_id]
        if nvpair(existing, 'ip') != checked_ipmi['ip'] or nvpair(existing, 'pcmk_host_list') != address:
            raise ValueError('기존 fencing 리소스와 추가 호스트의 IPMI 설정이 일치하지 않습니다.')
    command_json(a, ['python3', '-c', CONFIGURE_FENCING], {
        **checked_ipmi, 'id': fence_id, 'address': address, 'create': fence_id not in devices,
    }, target=peer, record=False)
    a.command(['findmnt', '--mountpoint', GFS_MOUNT, '--types', 'gfs2'], target=peer)
    journals = a.command(['gfs2_edit', '-p', 'jindex', disk], target=peer)
    found = set(re.findall(r'(?im)\bjournal(\d+)\b', journals))
    if not found:
        raise RuntimeError('GFS2 저널 수를 확인할 수 없습니다.')
    missing = node_count - len(found)
    if missing > 0:
        a.command(['gfs2_jadd', '-j', str(missing), GFS_MOUNT], target=peer, timeout=180)
    return filesystem.get('id')


PREPARE_LVM = """import json, pathlib, re, subprocess, sys
required = set(json.load(sys.stdin))
report = subprocess.check_output(['pvs', '--devicesfile', '', '--readonly', '--noheadings', '--separator', ':',
                                  '-o', 'pv_uuid,pv_name'], text=True)
found = {}
for line in report.splitlines():
    fields = [item.strip() for item in line.split(':')]
    if len(fields) == 2 and fields[0] in required:
        found.setdefault(fields[0], set()).add(fields[1])
if set(found) != required or any(len(paths) != 1 for paths in found.values()):
    sys.exit('새 호스트에서 기존 GFS2 공유 디스크를 모두 식별할 수 없습니다.')
config = pathlib.Path('/etc/lvm/lvm.conf')
text = config.read_text()
for section, key in [('global', 'use_lvmlockd'), ('devices', 'use_devicesfile')]:
    start = re.search(r'^\\s*' + section + r'\\s*\\{', text, re.M)
    if not start:
        sys.exit('LVM 설정에서 ' + section + ' 항목을 찾을 수 없습니다.')
    tail = text[start.end():]
    end = re.search(r'^}\\s*$', tail, re.M)
    if not end:
        sys.exit('LVM 설정 범위를 확인할 수 없습니다.')
    body, count = re.subn(r'^([ \\t]*)#?[ \\t]*' + key + r'\\s*=\\s*[01][ \\t]*$', r'\\g<1>' + key + ' = 1',
                          tail[:end.start()], count=1, flags=re.M)
    if not count:
        body = '\\n    ' + key + ' = 1' + body
    text = text[:start.end()] + body + tail[end.start():]
sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
from node_setup import atomic_write
before = config.read_bytes()
if text.encode() != before:
    atomic_write(config, text.encode(), config.stat().st_mode & 0o777)
    if subprocess.run(['lvmconfig', '--validate'], capture_output=True).returncode:
        atomic_write(config, before, config.stat().st_mode & 0o777)
        sys.exit('새 호스트의 LVM 구성 검증에 실패했습니다.')
for paths in found.values():
    subprocess.run(['lvmdevices', '--adddev', next(iter(paths))], check=True)
subprocess.run(['restorecon', str(config)], check=True)
"""


CONFIGURE_FENCING = """import json, subprocess, sys
settings = json.load(sys.stdin)
def run(args):
    return subprocess.run(args, capture_output=True).returncode == 0
fields = ['ip=' + settings['ip'], 'username=' + settings['user'], 'password=' + settings['password']]
if not run(['fence_ipmilan', '--ip=' + settings['ip'], '--username=' + settings['user'],
            '--password=' + settings['password'], '--lanplus', '--action=status']):
    sys.exit('추가 호스트의 IPMI 전원 상태를 조회하지 못했습니다.')
if settings['create'] and not run(['pcs', 'stonith', 'create', settings['id'], 'fence_ipmilan', *fields,
        'ipport=623', 'lanplus=1', 'method=onoff', 'delay=10', 'pcmk_host_list=' + settings['address'],
        'pcmk_off_action=off', 'pcmk_reboot_action=off']):
    sys.exit('추가 호스트의 fencing 리소스 생성에 실패했습니다.')
"""


def add_pcs_node(a, peer, address, filesystem=None, name=None):
    config = a.command(['corosync-cmapctl', 'nodelist.node'], target=peer, record=False)
    is_member = address in re.findall(r'(?m)^nodelist\.node\.\d+\.ring0_addr \(str\) = (\S+)', config)
    if not is_member:
        a.command(['chpasswd'], stdin=b'hacluster:password\n', record=False)
        a.command(['systemctl', 'enable', '--now', 'pcsd'])
        try:
            a.command(['pcs', 'host', 'auth', address, '-u', 'hacluster', '-p', 'password'],
                      target=peer, record=False)
        except RuntimeError as error:
            message = NETWORK_ERROR + ' PCS 인증 연결을 확인해 주세요. ' + address
            emit(a, message)
            raise RuntimeError(message) from error
        a.command(['pcs', 'cluster', 'node', 'add', address], target=peer, timeout=120)
    if filesystem:
        fence_id = 'fence-' + name
        constraints = get_cib(a, peer).findall('./constraints/rsc_location')
        if not any(item.get('rsc') == fence_id and item.get('node') == address
                   and item.get('score') == '-INFINITY' for item in constraints):
            a.command(['pcs', 'constraint', 'location', 'add', fence_id + '-avoid-self',
                       fence_id, address, '-INFINITY'], target=peer)
    a.command(['pcs', 'cluster', 'enable'], timeout=20)
    a.command(['pcs', 'cluster', 'start'], timeout=60)

    def online():
        status = pcs_xml(a, peer)
        node = next((node for node in status.findall('./nodes/node') if node.get('name') == address), None)
        return node is not None and node.get('online') == 'true'

    try:
        wait_until(online, NETWORK_ERROR + ' PCS 온라인 상태를 확인할 수 없습니다. ' + address)
    except RuntimeError as error:
        emit(a, str(error))
        raise
    if not filesystem:
        return

    def storage_online():
        resources = pcs_xml(a, peer).findall('./resources//resource')
        return all(any(item.get('id', '').split(':')[0] == identifier
                       and item.get('role', 'Started') == 'Started'
                       and any(running.get('name') == address for running in item.findall('node'))
                       for item in resources)
                   for identifier in ('glue-dlm', 'glue-lvmlockd', filesystem))

    wait_until(storage_online, '추가 호스트에서 GFS2와 DLM이 시작되지 않았습니다. ' + address)


def sync_migration_keys(a, row, previous, pcs_address, cluster):
    public = '/etc/ssh/ssh_host_ed25519_key.pub'
    new_targets = [row['hostname'], row['ablecube'], pcs_address]
    new_key = a.command(['cat', public], record=False)
    local_keys = []
    for peer in previous:
        if not any(value in (peer['ablecube'], peer.get('ablecubePn'))
                   for value in cluster['pcsCluster'].values() if value):
            continue
        hostname = peer['hostname']
        existing_key = a.command(['cat', public], target=hostname, record=False)
        targets = [hostname, peer['ablecube']]
        if peer.get('ablecubePn'):
            targets.append(peer['ablecubePn'])
        local_keys.append([list(dict.fromkeys(targets)), existing_key])
        command_json(a, ['python3', '-c', UPDATE_KNOWN_HOSTS],
                     [[list(dict.fromkeys(new_targets)), new_key]], target=hostname)
    command_json(a, ['python3', '-c', UPDATE_KNOWN_HOSTS], local_keys)


UPDATE_KNOWN_HOSTS = """import fcntl, json, os, pathlib, subprocess, sys
root = pathlib.Path('/root/.ssh')
root.mkdir(mode=0o700, exist_ok=True)
path = root / 'known_hosts'
with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600), 'a+') as file:
    fcntl.flock(file, fcntl.LOCK_EX)
    for aliases, key in json.load(sys.stdin):
        key_type, encoded = key.split()[:2]
        if key_type != 'ssh-ed25519':
            sys.exit('SSH 호스트 공개키 형식을 확인해 주세요.')
        for alias in aliases:
            result = subprocess.run(['ssh-keygen', '-F', alias, '-f', str(path)], capture_output=True, text=True)
            lines = [line.split() for line in result.stdout.splitlines() if not line.startswith('#')]
            if any(len(line) > 2 and line[1] == key_type and line[2] != encoded for line in lines):
                sys.exit('기존 SSH 호스트 키와 다릅니다. ' + alias)
            if not any(len(line) > 2 and line[1:3] == [key_type, encoded] for line in lines):
                file.seek(0)
                previous = file.read()
                file.write(('\\n' if previous and not previous.endswith('\\n') else '') +
                           ' '.join([alias, key_type, encoded]) + '\\n')
                file.flush()
"""


SYNC_PROFILE = """import json, pathlib, sys
sys.path.insert(0, '/usr/libexec/ablestack/node-agent')
from node_setup import atomic_write
profile, entries, local_entries = json.load(sys.stdin)
path = pathlib.Path('/etc/hosts')
text = path.read_text()
if local_entries and profile:
    local_name = profile['clusterConfig']['addedHost']
    lines = []
    for line in text.splitlines():
        content, sep, comment = line.partition('#')
        values = content.split()
        if len(values) > 1 and values[0] in ('127.0.0.1', '127.0.1.1', '::1') and local_name in values[1:]:
            values = [value for index, value in enumerate(values) if index == 0 or value != local_name]
            line = '\\t'.join(values) + ((' ' + sep + comment) if sep else '') if len(values) > 1 else sep + comment
        lines.append(line)
    text = '\\n'.join(lines) + '\\n'
known = {}
for line in text.splitlines():
    values = line.split('#', 1)[0].split()
    if values:
        for alias in values[1:]:
            known.setdefault(alias, set()).add(values[0])
new_lines = []
for address, aliases in entries + local_entries:
    missing = []
    for alias in aliases:
        if alias not in known:
            missing.append(alias)
        elif address not in known[alias] or len(known[alias]) > 1:
            sys.exit('기존 /etc/hosts에서 주소가 다른 이름을 확인해 주세요. ' + alias)
    if missing:
        new_lines.append(address + '\\t' + ' '.join(missing))
if new_lines or (local_entries and text != path.read_text()):
    atomic_write(path, (text.rstrip('\\n') + '\\n' + '\\n'.join(new_lines) + '\\n').encode(),
                 path.stat().st_mode & 0o777)
if profile is not None:
    path = pathlib.Path('/usr/share/cockpit/ablestack/tools/properties/cluster.json')
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    atomic_write(path, (json.dumps(profile, indent=4) + '\\n').encode(), mode)
"""


def host_entries(row):
    index = str(int(row['index']))
    return [(row[field], [alias]) for field, alias in (
        ('ablecube', row['hostname']), ('ablecubePn', 'pn-ablecube' + index),
        ('scvmMngt', 'scvm' + index + '-mngt'), ('scvm', 'scvm' + index), ('scvmCn', 'cn-scvm' + index))
            if row.get(field)]


def add_host(a, payload):
    cluster = payload['existing_cluster']
    data = payload['cluster']
    kind = cluster['type']
    if kind not in SUPPORTED_TYPES or data['type'] != kind:
        raise ValueError('기존 cluster.json의 클러스터 종류를 확인해 주세요.')
    name = node_name(socket.gethostname().split('.')[0])
    if name != data['new_hostname']:
        raise ValueError('현재 호스트의 이름과 추가할 호스트 이름이 일치해야 합니다.')
    new_row, = [row for row in data['hosts'] if row['hostname'] == name]
    previous = sorted((item for item in cluster['hosts'] if item['hostname'] != name),
                      key=lambda item: int(item['index']))
    if not previous or len(previous) >= 128:
        raise ValueError('기존 호스트 목록을 확인해 주세요.')
    fields = ['ablecube']
    if kind == 'ablestack-hci':
        fields += ['ablecubePn', 'scvmMngt', 'scvm', 'scvmCn']
    elif str(cluster.get('iscsi_storage', 'false')).lower() == 'true':
        fields.append('ablecubePn')
    row = dict(hostname=name, **{field: ipv4(new_row[field]) for field in fields})
    for value in row.values():
        if any(value in item.values() for item in previous):
            raise ValueError('이미 기존 클러스터에 등록된 이름 또는 IP입니다. ' + value)
    issuer = node_name(previous[0]['hostname'])
    prepared_with_existing_center = cloud_center(cluster, kind)['mode'] == 'external'
    storage_only_hci = kind == 'ablestack-hci' and prepared_with_existing_center
    address = row['ablecube'] if storage_only_hci else run(a, '기존 PCS 관리망과 추가 호스트의 연결 확인',
                                                           lambda: management_network(a, cluster, row, previous))
    argv = ['python3', AGENT_DIR + '/cluster_extension.py', 'request']
    request = {'name': name, 'base': {'clusterConfig': cluster}, 'host': row, 'pcs_address': address}
    def issue_registration():
        try:
            return json.loads(command_json(a, argv, request, timeout=300, record=False))
        except RuntimeError as error:
            if NETWORK_ERROR in str(error):
                emit(a, NETWORK_ERROR)
            raise

    enrollment = run(a, '기존 클러스터 CA로 추가 호스트 통신 등록 발급', issue_registration)
    profile = enrollment['profile']
    run(a, '추가 호스트 통신 등록 적용', lambda: command_json(a,
        ['python3', AGENT_DIR + '/cluster_enrollment.py', 'prepare', '--source', 'existing'],
        {'cluster': profile, 'registration': enrollment['registration']}, timeout=300, record=False))

    def connected():
        verify_agents(a, enrollment['previous_nodes'], name)
        return True

    run(a, '기존 노드와 추가 호스트의 양방향 통신 확인',
        lambda: wait_until(connected, 'Cube Agent 통신이 완료되지 않았습니다.'))
    settings = json.loads(a.command(['cat', PLUGIN + '/tools/properties/ablestack.json'],
                                    target=issuer, record=False))
    center = cloud_center(settings, kind)
    if prepared_with_existing_center and center['mode'] != 'external':
        center = cloud_center(cluster, kind)
    existing_center = center['mode'] == 'external'
    if not storage_only_hci:
        cib = get_cib(a, issuer)
        gfs = kind == 'ablestack-vm'
        if not existing_center:
            run(a, 'CCVM 마이그레이션용 호스트 공개키 등록',
                lambda: sync_migration_keys(a, row, previous, address, cluster))
            run(a, '기존 클라우드센터 VM의 실행 환경 준비', lambda: copy_ccvm(a, issuer, cib, gfs, previous))
        filesystem = None
        if gfs:
            node_count = 1 + sum(bool(value) and value != address for value in cluster['pcsCluster'].values())
            filesystem = run(a, 'GFS2 공유 디스크, fencing, DLM 및 저널 준비',
                             lambda: gfs_prepare(a, issuer, cib, address, name, data['ipmi'], node_count))
        run(a, '기존 PCS 클러스터에 추가 호스트 가입', lambda: add_pcs_node(a, issuer, address, filesystem, name))

    def sync():
        old_names = [item['hostname'] for item in previous]
        new = next(item for item in profile['clusterConfig']['hosts'] if item['hostname'] == name)
        entries = host_entries(new)
        script = ['python3', '-c', SYNC_PROFILE]
        for node in enrollment['previous_nodes']:
            if node != issuer:
                command_json(a, script, [profile if node in old_names else None, entries, []], target=node)
        all_entries = [pair for item in profile['clusterConfig']['hosts'] for pair in host_entries(item)]
        aliases = [(new['ablecube'], ['ablecube'])]
        if ccvm_ip := profile['clusterConfig'].get('ccvm', {}).get('ip'):
            aliases.append((ccvm_ip, ['ccvm', 'ccvm-mngt']))
        for field, alias in [('ablecubePn', 'pn-ablecube'), ('scvmMngt', 'scvm-mngt'),
                             ('scvm', 'scvm'), ('scvmCn', 'cn-scvm')]:
            if new.get(field):
                aliases.append((new[field], [alias]))
        command_json(a, script, [profile, all_entries, aliases])
        command_json(a, script, [profile, entries, []], target=issuer)
    run(a, '기존 호스트와 추가 호스트에 클러스터 구성 파일 동기화', sync)
    sync_known_hosts(a, profile=profile['clusterConfig'])

    if existing_center:
        checked(a, 'common/center_progress.py', ['cloud-center-config', json.dumps(center)])
    for section, key in [('bootstrap', 'ccvm'), ('bootstrap', 'gfs_configure'), ('monitoring', 'wall')]:
        if existing_center and key != 'gfs_configure':
            continue
        if str(settings.get(section, {}).get(key, False)).lower() == 'true':
            flag(a, section, key)
    return {'code': 200, 'message': '추가 호스트 구성이 완료되었습니다.'}
