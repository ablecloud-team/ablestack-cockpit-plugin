"""Validate SCVM storage bonds and render storage NetworkManager profiles."""
from ipaddress import IPv4Address, IPv4Interface
import re


DEFAULT_MTU = 9000
MIN_MTU = 68
MAX_MTU = 65535
# createScvmXml assigns guest slots to management, PN1, CN1, PN2, CN2 in order.
GUEST_SLOTS = {'pn': (21, 23), 'cn': (22, 24)}
GUEST_NICS = {role: tuple(f'enp0s{slot}' for slot in slots) for role, slots in GUEST_SLOTS.items()}
BOND_MODES = ('balance-rr', 'active-backup', 'balance-xor', 'broadcast', '802.3ad', 'balance-tlb', 'balance-alb')
PRIMARY_MODES = ('active-backup', 'balance-tlb', 'balance-alb')
ARP_MODES = ('balance-rr', 'active-backup', 'balance-xor', 'broadcast')
PCI_ADDRESS = re.compile(r'[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]', re.I)
BOND_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_.-]{0,14}')
MAC_ADDRESS = re.compile(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', re.I)
RESERVED_NICS = {'lo', 'enp0s20', *GUEST_NICS['pn'], *GUEST_NICS['cn']}
MAX_MILLISECONDS = 2**31 - 1


def milliseconds(settings, key, default, minimum=0):
    value = settings.get(key, default)
    if type(value) is not int or not minimum <= value <= MAX_MILLISECONDS:
        raise ValueError('본딩의 링크 검사 주기와 지연 시간을 확인해 주세요.')
    return value


def arp_targets(settings):
    targets = settings.get('arp_targets', [])
    if not isinstance(targets, list) or not 1 <= len(targets) <= 16:
        raise ValueError('ARP 대상 IPv4 주소를 1~16개 입력해 주세요.')
    parsed = [IPv4Address(target) for target in targets if isinstance(target, str)]
    if len(parsed) != len(targets) or len(set(parsed)) != len(parsed) or any(
        address.is_multicast or address.is_unspecified or int(address) == 0xffffffff for address in parsed
    ):
        raise ValueError('중복되지 않는 ARP 대상 유니캐스트 IPv4 주소를 입력해 주세요.')
    return [str(address) for address in parsed]


def normalize_bond(role, settings, selected):
    if not isinstance(settings, dict):
        raise ValueError(f'{role.upper()} 본딩 설정을 확인해 주세요.')
    name = settings.get('name', f'bond-{role}')
    if not isinstance(name, str) or not BOND_NAME.fullmatch(name) or name in RESERVED_NICS:
        raise ValueError(f'{role.upper()} 본드 이름을 확인해 주세요.')
    mode = settings.get('mode', 'active-backup')
    monitoring = settings.get('monitoring', 'mii')
    if mode not in BOND_MODES or monitoring not in ('mii', 'arp'):
        raise ValueError(f'{role.upper()} 본딩 모드 또는 링크 모니터링 방식을 확인해 주세요.')
    interval = milliseconds(settings, 'interval_ms', 100, minimum=1)
    mtu = settings.get('mtu', DEFAULT_MTU)
    if type(mtu) is not int or not MIN_MTU <= mtu <= MAX_MTU:
        raise ValueError(f'{role.upper()} MTU는 {MIN_MTU}~{MAX_MTU} 사이의 정수로 입력해 주세요.')
    result = {'name': name, 'mode': mode, 'monitoring': monitoring, 'interval_ms': interval, 'mtu': mtu}

    primary = settings.get('primary', '')
    if primary:
        if mode not in PRIMARY_MODES or primary not in selected:
            raise ValueError(f'{role.upper()} 주 NIC는 이 본드에 선택한 NIC 중 하나여야 합니다.')
        result['primary'] = GUEST_NICS[role][selected.index(primary)]

    mac = settings.get('mac', '')
    if mac:
        if not isinstance(mac, str) or not MAC_ADDRESS.fullmatch(mac) or int(mac[:2], 16) & 1 or int(mac.replace(':', ''), 16) == 0:
            raise ValueError(f'{role.upper()} 본드 MAC에 유니캐스트 MAC 주소를 입력해 주세요.')
        result['mac'] = mac.lower()

    if monitoring == 'arp':
        if mode not in ARP_MODES:
            raise ValueError(f'{role.upper()} 본딩 모드에서는 MII 링크 모니터링을 사용해 주세요.')
        result['arp_targets'] = arp_targets(settings)
    else:
        for field in ('updelay_ms', 'downdelay_ms'):
            delay = milliseconds(settings, field, 0)
            if delay % interval:
                raise ValueError(f'{role.upper()} 링크 지연 시간은 검사 주기의 배수여야 합니다.')
            result[field] = delay

    if mode == '802.3ad':
        rate = settings.get('lacp_rate', 'slow')
        if rate not in ('slow', 'fast'):
            raise ValueError(f'{role.upper()} LACP 전송 주기를 확인해 주세요.')
        result['lacp_rate'] = rate
    return result


def normalize_storage_bonds(settings, selected=None):
    if settings is None:
        settings = {}
    if not isinstance(settings, dict) or settings.keys() - GUEST_NICS.keys():
        raise ValueError('PN과 CN의 본딩 설정을 확인해 주세요.')
    members = GUEST_NICS if selected is None else selected
    bonds = {role: normalize_bond(role, settings.get(role, {}), members[role]) for role in GUEST_NICS}
    if bonds['pn']['name'] == bonds['cn']['name']:
        raise ValueError('PN과 CN의 본드 이름은 서로 달라야 합니다.')
    if bonds['pn'].get('mac') and bonds['pn']['mac'] == bonds['cn'].get('mac'):
        raise ValueError('PN과 CN의 본드 MAC 주소는 서로 달라야 합니다.')
    return bonds


def passthrough_bonds(definition):
    pairs = {role: definition.get(f'{network}_nic_passthrough_bonding_list')
             for role, network in (('pn', 'server'), ('cn', 'replication'))}
    if any(not isinstance(pair, list) or len(pair) != 2 or
           any(not isinstance(nic, str) or not PCI_ADDRESS.fullmatch(nic) for nic in pair)
           for pair in pairs.values()):
        raise ValueError('PN과 CN에 물리 PCI NIC를 각각 두 개씩 선택해 주세요.')
    if len({nic.lower() for pair in pairs.values() for nic in pair}) != 4:
        raise ValueError('PN과 CN에 서로 다른 물리 NIC 네 개를 선택해 주세요.')
    return normalize_storage_bonds(definition.get('storage_bonds'), pairs)


def bond_profiles(role, bond, address):
    name = bond['name']
    options = {'mode': bond['mode']}
    if bond['monitoring'] == 'mii':
        options.update(miimon=bond['interval_ms'], updelay=bond['updelay_ms'], downdelay=bond['downdelay_ms'])
    else:
        options.update(miimon=0, arp_interval=bond['interval_ms'], arp_ip_target=','.join(bond['arp_targets']))
    if bond.get('primary'):
        options['primary'] = bond['primary']
    if bond.get('lacp_rate'):
        options['lacp_rate'] = bond['lacp_rate']

    mtu = bond['mtu']
    ethernet = {'mtu': mtu}
    if bond.get('mac'):
        ethernet['cloned-mac-address'] = bond['mac']
    # The SCVM communication check reads the controller profiles by storage network role.
    yield f'storage-{role}', connection_profile(name, 'bond', {
        'ethernet': ethernet,
        'bond': options,
        'ipv4': {'method': 'manual', 'address1': IPv4Interface(address), 'never-default': 'true'},
        'ipv6': {'method': 'disabled'},
    }, **{'autoconnect-slaves': 1})

    for nic in GUEST_NICS[role]:
        yield nic, connection_profile(nic, 'ethernet', {'ethernet': {'mtu': mtu}},
                                      master=name, **{'slave-type': 'bond'})


def passthrough_profile(role, address):
    name = f'ablestack-storage-{role}'
    slot = GUEST_SLOTS[role][0]
    return name, connection_profile(name, 'ethernet', {
        'match': {'path': f'pci-0000:00:{slot:02x}.0;'},
        'ethernet': {'mtu': DEFAULT_MTU},
        'ipv4': {'method': 'manual', 'address1': IPv4Interface(address), 'never-default': 'true'},
        'ipv6': {'method': 'disabled'},
    }, bind_interface=False)


def connection_profile(name, kind, sections, *, bind_interface=True, **connection_options):
    connection = {'id': name, 'type': kind, 'autoconnect': 'true', 'autoconnect-priority': 120}
    if bind_interface:
        connection['interface-name'] = name
    connection.update(connection_options)
    return '\n'.join(f'[{section}]\n' + ''.join(f'{key}={value}\n' for key, value in options.items())
                     for section, options in {'connection': connection, **sections}.items())


def pci_naming_rules():
    # A bond can give its ports the same MAC, so name them by guest PCI address.
    slots = sorted({20, *GUEST_SLOTS['pn'], *GUEST_SLOTS['cn']})
    return ''.join(f'SUBSYSTEM=="net", ACTION=="add", KERNELS=="0000:00:{slot:02x}.0", '
                   f'ATTR{{type}}=="1", NAME="enp0s{slot}"\n' for slot in slots)
