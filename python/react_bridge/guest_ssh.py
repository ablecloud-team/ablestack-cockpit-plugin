"""Publish authenticated VM host keys without an SSH trust-on-first-use prompt."""
import base64
from concurrent.futures import ThreadPoolExecutor
import fcntl
import ipaddress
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


BEGIN = '# BEGIN ABLESTACK VM SSH HOST KEYS'
END = '# END ABLESTACK VM SSH HOST KEYS'
COMMENT = 'ablestack-vm:'
HOST_NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*\.?')
KEY_TYPES = {'ssh-ed25519', 'ssh-rsa', 'ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521'}
STORAGE_TYPES = {'ablestack-hci', 'ablestack-hci-filesystem', 'powerflex'}


def scvm_id(row):
    return f"scvm{int(row['index'])}"


def valid_key(kind, encoded):
    if kind not in KEY_TYPES or len(encoded) > 16384:
        return False
    try:
        binary = base64.b64decode(encoded, validate=True)
    except ValueError:
        return False
    length = int.from_bytes(binary[:4], 'big')
    return binary[4:4 + length] == kind.encode() and len(binary) > 4 + length


def read_host_keys():
    effective = subprocess.run(['/usr/sbin/sshd', '-T'], capture_output=True, text=True, check=True, timeout=5).stdout
    ports, keys = set(), set()
    for line in effective.splitlines():
        field, _, value = line.partition(' ')
        if field == 'port':
            ports.add(int(value))
        if field == 'hostkey':
            public_file = Path(value + '.pub')
            if public_file.is_file():
                parts = public_file.read_text().split(None, 2)
                if len(parts) >= 2 and valid_key(*parts[:2]):
                    keys.add(tuple(parts[:2]))
    if not ports or not keys:
        raise ValueError('활성화된 SSH 호스트 공개키 또는 포트를 읽을 수 없습니다.')
    return {'ports': sorted(ports), 'keys': sorted(keys)}


def address(value):
    return str(ipaddress.ip_interface(value).ip)


def vm_addresses(profile):
    result = {}
    if profile.get('type') in STORAGE_TYPES:
        for row in profile['hosts']:
            result[scvm_id(row)] = sorted({address(row[key]) for key in ('scvmMngt', 'scvm', 'scvmCn') if row.get(key)})
    if ccvm_ip := profile.get('ccvm', {}).get('ip'):
        result['ccvm'] = [address(ccvm_ip)]
    return result


def host_tokens(addresses, hosts_text):
    """Resolve short aliases using the recipient's hosts file, including contextual scvm."""
    ip_to_vm = {}
    for vm, ips in addresses.items():
        for ip in ips:
            ip_to_vm.setdefault(ip, set()).add(vm)
    names = {}
    for line in hosts_text.splitlines():
        fields = line.partition('#')[0].split()
        if len(fields) < 2:
            continue
        try:
            ip = address(fields[0])
        except ValueError:
            continue
        for name in fields[1:]:
            if HOST_NAME.fullmatch(name):
                names.setdefault(name.lower(), set()).update(ip_to_vm.get(ip, {None}))
    aliases = {vm: {ip for ip in ips if ip_to_vm[ip] == {vm}} for vm, ips in addresses.items()}
    for name, vms in names.items():
        if len(vms) == 1 and None not in vms:
            vm, = vms
            aliases[vm].add(name)
    return aliases


def host_port(host, port):
    return host if port == 22 else f'[{host}]:{port}'


def merge_known_hosts(existing, hosts_text, addresses, observed):
    lines = existing.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [index for index, line in enumerate(lines) if line.strip() == END]
    if len(starts) != len(ends) or len(starts) > 1 or (starts and starts[0] >= ends[0]):
        raise ValueError('SSH 호스트 키 관리 구간을 확인해 주세요.')
    start = starts[0] if starts else len(lines)
    end = ends[0] if ends else len(lines)
    aliases = host_tokens(addresses, hosts_text)
    records = []

    # A temporarily offline VM can keep its previously authenticated keys.
    # Retain each cached entry only for names still associated with the same VM.
    for line in lines[start + 1:end]:
        parts = line.split()
        if len(parts) != 4 or not parts[3].startswith(COMMENT):
            continue
        vm = parts[3].removeprefix(COMMENT)
        if vm in observed or vm not in aliases or not valid_key(*parts[1:3]):
            continue
        safe_hosts = []
        for token in parts[0].split(','):
            match = re.fullmatch(r'\[([^\]]+)\]:\d+', token)
            if (match[1] if match else token) in aliases[vm]:
                safe_hosts.append(token)
        if safe_hosts:
            records.append((vm, ','.join(safe_hosts), *parts[1:3]))

    for vm, identity in observed.items():
        tokens = ','.join(sorted(host_port(host, port) for host in aliases[vm] for port in identity['ports']))
        if tokens:
            records.extend((vm, tokens, kind, key) for kind, key in identity['keys'])
    prefix = ''.join(lines[:start])
    if records:
        if prefix and not prefix.endswith('\n'):
            prefix += '\n'
        managed = ''.join(f'{tokens} {kind} {key} {COMMENT}{vm}\n' for vm, tokens, kind, key in sorted(records))
        prefix += f'{BEGIN}\n{managed}{END}\n'
    return prefix + ''.join(lines[end + 1:])


def publish_known_hosts(addresses, observed, path=Path('/etc/ssh/ssh_known_hosts'),
                        hosts_path=Path('/etc/hosts'), lock_path=Path('/run/ablestack-vm-known-hosts.lock')):
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if info and not stat.S_ISREG(info.st_mode):
            raise ValueError(f'{path} 일반 파일인지 확인해 주세요.')
        existing = path.read_bytes().decode('utf-8', 'surrogateescape') if info else ''
        contents = merge_known_hosts(existing, hosts_path.read_text(), addresses, observed)
        if contents == existing:
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.ablestack-known-hosts-', delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(contents.encode('utf-8', 'surrogateescape'))
                stream.flush()
                os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode) if info else 0o644)
                if info:
                    os.fchown(stream.fileno(), info.st_uid, info.st_gid)
                    for attr in os.listxattr(path):
                        os.setxattr(temporary, attr, os.getxattr(path, attr))
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)


def sync_known_hosts(a, required=(), profile=None):
    from progress import emit

    profile = a.cluster() if profile is None else profile
    addresses = vm_addresses(profile)
    if not set(required) <= addresses.keys():
        raise ValueError('등록할 가상머신을 클러스터 구성에서 찾을 수 없습니다.')
    source = Path(__file__).read_text()
    failures = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired)

    def receive(vm):
        result = json.loads(a.command(['/usr/bin/python3', '-c', source, 'read'], target=vm, timeout=12, record=False))
        if not isinstance(result, dict):
            raise ValueError('SSH 호스트 공개키 응답을 확인해 주세요.')
        ports = result.get('ports', [])
        keys = result.get('keys', [])
        if not isinstance(ports, list) or not ports or not all(type(port) is int and 1 <= port <= 65535 for port in ports):
            raise ValueError('SSH 포트 응답을 확인해 주세요.')
        if not isinstance(keys, list) or not keys or not all(
                isinstance(key, list) and len(key) == 2 and all(isinstance(part, str) for part in key) and valid_key(*key)
                for key in keys):
            raise ValueError('SSH 호스트 공개키 응답을 확인해 주세요.')
        return result

    def exchange(pool, targets, task):
        results, errors = {}, {}
        pending = {node: pool.submit(task, node) for node in targets}
        for node, future in pending.items():
            try:
                results[node] = future.result()
            except failures as error:
                errors[node] = str(error)
        return results, errors

    def retry_required(pool, results, errors, task, mandatory):
        # A newly deployed SCVM may briefly go offline for the bonding reboot.
        for _ in range(2):
            if not (pending := mandatory & errors.keys()):
                break
            time.sleep(3)
            recovered, failed = exchange(pool, pending, task)
            results.update(recovered)
            for node in recovered:
                del errors[node]
            errors.update(failed)

    def failure_message(message, errors, mandatory):
        return message + ' ' + ', '.join(f'{node} ({errors[node]})' for node in sorted(mandatory))

    required = set(required)
    with ThreadPoolExecutor(max_workers=8) as pool:
        observed, unavailable = exchange(pool, addresses, receive)
        retry_required(pool, observed, unavailable, receive, required)
        if missing := required & unavailable.keys():
            raise RuntimeError(failure_message('가상머신 SSH 호스트 공개키를 확인하지 못했습니다.', unavailable, missing))
        if not observed:
            return
        local = socket.gethostname().split('.', 1)[0]
        payload = json.dumps([addresses, observed]).encode()

        def send(node):
            if node == local:
                publish_known_hosts(addresses, observed)
            else:
                a.command(['/usr/bin/python3', '-c', source, 'write'], target=node, stdin=payload, timeout=12, record=False)

        written, failed = exchange(pool, sorted({row['hostname'] for row in profile['hosts']} | set(observed)), send)
        mandatory = required | {local} if required else set()
        retry_required(pool, written, failed, send, mandatory)
        if missing := mandatory & failed.keys():
            raise RuntimeError(failure_message('SSH 호스트 키를 등록하지 못했습니다.', failed, missing))
        if failed:
            emit(a, '일부 노드에 가상머신 SSH 호스트 키를 등록하지 못했습니다. ' + ', '.join(sorted(failed)))


if __name__ == '__main__':
    action, = sys.argv[1:]
    if action == 'read':
        print(json.dumps(read_host_keys()))
    elif action == 'write':
        publish_known_hosts(*json.load(sys.stdin))
    else:
        raise ValueError('Unsupported VM SSH host key action')
