#!/usr/bin/env python3
"""Check storage-network jumbo frames from a single SCVM; stdin contains the host's /etc/hosts."""
from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser, Error as ConfigError
import ipaddress
from math import ceil
import os
from pathlib import Path
import subprocess
import sys
import time

PREFIX = '[ABLESTACK-PROGRESS] '
PING_COUNT = 3
PING_TIMEOUT = 4
PROBE_WORKERS = 8
RECHECK_COUNT = 3
RECHECK_DELAY = 10
NETWORK_PROFILES = Path('/etc/NetworkManager/system-connections')
DEFAULT_MTU = 9000
IPV4_ICMP_HEADER_BYTES = 28


def progress(message):
    print(PREFIX + message, flush=True)


def failure_guidance():
    progress('통신 실패의 가능한 원인은 다음과 같습니다.')
    progress('1. 스토리지 네트워크의 NIC·브릿지·VLAN·MTU가 올바르게 구성되지 않았을 수 있습니다.')
    progress('2. 일부 스토리지센터 가상머신이 아직 배포 중이거나 초기 네트워크 설정을 적용 중일 수 있습니다.')
    progress('3. 케이블 연결이나 스위치 포트 설정으로 인해 통신이 원활하지 않을 수 있습니다.')
    progress('잠시 후 스토리지센터 구성하기를 다시 실행해 주십시오.')
    progress('같은 증상이 계속 반복되면 각 SCVM과 호스트의 스토리지 네트워크 및 스위치의 VLAN·점보 프레임(MTU) 설정을 확인해 주십시오.')


def storage_targets(contents):
    targets = {}
    groups = set()
    entries = [line.split('#', 1)[0].split() for line in contents.splitlines()]
    # Exclude the entire CCVM IP, including storage aliases on another hosts-file row.
    excluded = {fields[0] for fields in entries
                if len(fields) >= 2 and any('ccvm' in name.lower() for name in fields[1:])}
    for fields in entries:
        if len(fields) < 2 or fields[0] in excluded:
            continue
        aliases = []
        for name in fields[1:]:
            short = name.lower().split('.')[0]
            if 'mngt' in short:
                continue
            if short.startswith('pn'):
                groups.add('pn')
            elif short.startswith('cn-scvm'):
                groups.add('cn-scvm')
            elif short.startswith('scvm'):
                groups.add('scvm')
            else:
                continue
            aliases.append(name)
        if aliases:
            address = str(ipaddress.IPv4Address(fields[0]))
            names = targets.setdefault(address, [])
            names.extend(name for name in aliases if name not in names)
    missing = {'pn', 'scvm', 'cn-scvm'} - groups
    if missing:
        raise ValueError('/etc/hosts에 검사할 스토리지망 주소가 없습니다: ' + ', '.join(sorted(missing)))
    return targets


def probe_timeout(target_count):
    batches = ceil(target_count / PROBE_WORKERS)
    round_timeout = batches * (PING_COUNT * PING_TIMEOUT + 3)
    return min(3600, 30 + (RECHECK_COUNT + 1) * round_timeout + RECHECK_COUNT * RECHECK_DELAY)


def storage_mtu(role, profiles):
    profile = ConfigParser(interpolation=None)
    try:
        with (profiles / f'ablestack-storage-{role}.nmconnection').open() as source:
            profile.read_file(source)
        mtu = profile.getint('ethernet', 'mtu', fallback=None)
    except FileNotFoundError:
        return DEFAULT_MTU
    except (ConfigError, ValueError) as error:
        raise ValueError(f'{role.upper()} 네트워크 설정에서 MTU를 읽을 수 없습니다.') from error
    if mtu is None or not 68 <= mtu <= 65535:
        raise ValueError(f'{role.upper()} 네트워크의 MTU 설정을 확인해 주세요.')
    return mtu


def check_address(address, mtu):
    payload = str(mtu - IPV4_ICMP_HEADER_BYTES)
    received = 0
    for _ in range(PING_COUNT):
        try:
            result = subprocess.run(
                ['ping', '-n', '-M', 'do', '-s', payload, '-c', '1', '-W', '2', address],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=PING_TIMEOUT,
                env=dict(os.environ, LC_ALL='C'))
            received += result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    return received == PING_COUNT


def check_jumbo(contents, profiles=NETWORK_PROFILES):
    targets = storage_targets(contents)
    network_mtu = {role: storage_mtu(role, profiles) for role in ('pn', 'cn')}
    target_mtu = {address: max(network_mtu['cn' if name.lower().startswith('cn-scvm') else 'pn']
                               for name in aliases) for address, aliases in targets.items()}
    # Limit parallel probes so retries still fit inside the Cube Agent command timeout.
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as executor:
        for attempt in range(RECHECK_COUNT + 1):
            if attempt:
                progress(f'스토리지 네트워크 통신을 {RECHECK_DELAY}초간 기다린 뒤 다시 검사합니다. ({attempt}/{RECHECK_COUNT})')
                time.sleep(RECHECK_DELAY)
            probes = executor.map(check_address, targets, target_mtu.values())
            failures = [address for address, reachable in zip(targets, probes) if not reachable]
            if not failures:
                progress('스토리지 네트워크 통신 검사가 정상적으로 완료되었습니다.')
                return 0

    for address in failures:
        progress(f"통신 실패: {'/'.join(targets[address])} ({address}), MTU {target_mtu[address]}")
    progress('스토리지 네트워크 통신 검사에 실패하여 스토리지센터 구성을 중단합니다.')
    return 1


if __name__ == '__main__':
    try:
        sys.exit(check_jumbo(sys.stdin.read()))
    except (OSError, ValueError) as error:
        progress('점보 프레임 검사를 시작할 수 없습니다: ' + str(error))
        sys.exit(1)
