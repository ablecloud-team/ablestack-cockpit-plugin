#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Copyright (c) 2021 ABLECLOUD Co. Ltd.

cloudinit iso를 생성하는 스크립트입니다.

* Writer  : 윤여천
ex)
/usr/bin/python3 /root/cockpit-plugin-ablestack/tools/cloudinit/gencloudinit.py --hostname scvm1 \
    --pubkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa.pub \
    --privkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa \
    --hosts /root/cockpit-plugin-ablestack/tools/cloudinit/hosts \
    --mgmt-nic=ens12 --mgmt-ip 10.10.14.150 --mgmt-prefix 16 --mgmt-gw 10.10.0.1 --dns 8.8.8.8 \
    --pn-nic ens13 --pn-ip 10.10.14.151 --pn-prefix 24\
    --cn-nic ens14 --cn-ip 10.10.14.152 --cn-prefix 24 --iso-path scvm.iso scvm

/usr/bin/python3 /root/cockpit-plugin-ablestack/tools/cloudinit/gencloudinit.py --hostname ccvm \
    --pubkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa.pub \
    --privkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa \
    --hosts /root/cockpit-plugin-ablestack/tools/cloudinit/hosts \
    --mgmt-nic=ens12 --mgmt-ip 10.10.14.150 --mgmt-prefix 16 --mgmt-gw 10.10.0.1 --dns 8.8.8.8 \
    [--sn-nic=ens12 --sn-ip 10.10.14.150 --sn-prefix 16 --sn-gw 10.10.0.1] \
    --iso-path ccvm.iso ccvm

최초작성일 : 2021-03-25
"""

import argparse
import base64
import datetime
import json
import logging
import pprint
import sys
import tempfile
import uuid

import yaml
from ablestack import *
import sh
import os

sys.path.insert(0, os.path.join(pluginpath, 'python', 'vm'))
from scvm_bonding import bond_profiles, normalize_storage_bonds, passthrough_profile, pci_naming_rules

nmcli_cmd = sh.Command('/usr/bin/nmcli')
ethtool = sh.Command('/usr/sbin/ethtool')

env = os.environ.copy()
env['LANG'] = "en_US.utf-8"
env['LANGUAGE'] = "en"

tmpdir = ''
"""
입력된 argument를 파싱하여 dictionary를 생성하는 함수

:return: args
"""
def argumentParser():
    tmp_parser = argparse.ArgumentParser(description='cloudinit iso를 생성하는 스크립트',
                                         epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')
    subparsers = tmp_parser.add_subparsers(help='select vm type action', dest='type')
    ccvm_parser = subparsers.add_parser('ccvm', help='Cloud Center Virtual Machine을 위한 cloudinit')
    scvm_parser = subparsers.add_parser('scvm', help='Storage Center Virtual Machine을 위한 cloudinit')
    pfmp_parser = subparsers.add_parser('pfmp', help='powerflex Install을 위한 cloudinit')
    gwvm_parser = subparsers.add_parser('gwvm', help='GateWay Virtual Machine을 위한 cloudinit')
    # 선택지 추가(동작 선택)
    tmp_parser.add_argument('--iso-path', metavar='ISO file', help="저장할 ISO파일 이름")
    tmp_parser.add_argument('--hostname', metavar='hostname', help="VM의 이름")
    tmp_parser.add_argument('--hosts', metavar='hosts file', help="hosts파일의 이름")
    tmp_parser.add_argument('--pubkey', metavar='Public Key File', help="Public Key File")
    tmp_parser.add_argument('--privkey', metavar='Private Key File', help="Private Key File")
    tmp_parser.add_argument('--mgmt-nic', metavar='Management NIC', help="관리 네트워크 nic의 이름")
    tmp_parser.add_argument('--mgmt-ip', metavar='Management IP', help="관리 네트워크 IP")
    tmp_parser.add_argument('--mgmt-prefix', metavar='Management prefix', help="관리 네트워크 prefix")
    tmp_parser.add_argument('--mgmt-gw', metavar='Management gw', help="관리 네트워크 gw")
    tmp_parser.add_argument('--dns', metavar='dns', help="dns")
    tmp_parser.add_argument('--sn-nic', metavar='Service NIC', help="서비스 네트워크 nic의 이름      (ccvm만)")
    tmp_parser.add_argument('--sn-ip', metavar='Service IP', help="서비스 네트워크 IP               (ccvm만)")
    tmp_parser.add_argument('--sn-prefix', metavar='Service prefix', help="서비스 네트워크 prefix   (ccvm만)")
    tmp_parser.add_argument('--sn-gw', metavar='Service gw', help="서비스 네트워크 gw               (ccvm만)")
    tmp_parser.add_argument('--sn-dns', metavar='Service dns', help="서비스 네트워크 dns               (ccvm만)")
    tmp_parser.add_argument('--pn-nic', metavar='Storage NIC',  help="스토리지 네트워크 NIC         ")
    tmp_parser.add_argument('--pn-ip', metavar='Storage IP',    help="스토리지 네트워크 IP          ")
    tmp_parser.add_argument('--pn-prefix', metavar='Service prefix', help="스토리지 네트워크 prefix ", default=24)
    tmp_parser.add_argument('--cn-nic', metavar='Cluster NIC',  help="클러스터 네트워크 NIC         ")
    tmp_parser.add_argument('--cn-ip', metavar='Cluster IP',    help="클러스터 네트워크 IP          ")
    tmp_parser.add_argument('--cn-prefix', metavar='Service prefix', help="클러스터 네트워크 prefix ", default=24)
    tmp_parser.add_argument('--storage-bonds', type=json.loads, help="SCVM PN·CN 본딩 설정 JSON")
    tmp_parser.add_argument('--storage-passthrough', action='store_true', help="SCVM PN·CN 단일 PCI NIC 패스스루")
    tmp_parser.add_argument('--master', action='store_const', dest='master', const=True, metavar='SCVM Master', help="SCVM의 마스터로 지정 (scvm만)", default=False)

    # ccvm_parser.add_argument('--hostname', metavar='hostname', help="VM의 이름")
    # ccvm_parser.add_argument('--mgmt-nic', metavar='Management NIC', help="관리 네트워크 nic의 이름")
    # ccvm_parser.add_argument('--pubkey', metavar='Public Key File', help="Public Key File")
    # ccvm_parser.add_argument('--privkey', metavar='Private Key File', help="Private Key File")
    # ccvm_parser.add_argument('--mgmt-ip', metavar='Management IP', help="관리 네트워크 IP")
    # ccvm_parser.add_argument('--mgmt-prefix', metavar='Management prefix', help="관리 네트워크 prefix")
    # ccvm_parser.add_argument('--mgmt-gw', metavar='Management gw', help="관리 네트워크 gw")
    # ccvm_parser.add_argument('--dns', metavar='dns', help="dns")
    #
    # scvm_parser.add_argument('--hostname', metavar='hostname', help="VM의 이름")
    # scvm_parser.add_argument('--mgmt-nic', metavar='Management NIC', help="관리 네트워크 nic의 이름")
    # scvm_parser.add_argument('--pubkey', metavar='Public Key File', help="Public Key File")
    # scvm_parser.add_argument('--privkey', metavar='Private Key File', help="Private Key File")
    # scvm_parser.add_argument('--mgmt-ip', metavar='Management IP', help="관리 네트워크 IP")
    # scvm_parser.add_argument('--mgmt-prefix', metavar='Management prefix', help="관리 네트워크 prefix")
    # scvm_parser.add_argument('--mgmt-gw', metavar='Management gw', help="관리 네트워크 gw")
    # scvm_parser.add_argument('--dns', metavar='dns', help="dns")
    # scvm_parser.add_argument('--pn-nic', metavar='Storage NIC', help="스토리지 네트워크 NIC")
    # scvm_parser.add_argument('--pn-ip', metavar='Storage IP', help="스토리지 네트워크 IP")
    # scvm_parser.add_argument('--cn-nic', metavar='Cluster NIC', help="클러스터 네트워크 NIC")
    # scvm_parser.add_argument('--cn-ip', metavar='Cluster IP', help="클러스터 네트워크 IP")

    # Version 추가
    tmp_parser.add_argument("-V", "--Version", action='version',
                            version="%(prog)s 1.0")
    return tmp_parser.parse_args()

json_file_path = pluginpath+"/tools/properties/cluster.json"

"""
ISO를 생성하는 함수

:param :filename :str 출력할 iso 파일명
:return iso 파일의 정보
"""
def genCloudInit(filename: str):
    genisoimage = sh.Command("/usr/bin/genisoimage")

    genisoimage("-output", filename, "-volid", "cidata", "-joliet", "-input-charset", "utf-8", "-rock",
                        f'{tmpdir}/user-data', f'{tmpdir}/meta-data''', f'{tmpdir}/network-config')
    os.chmod(filename, 0o600)
    item = {
        "ctime": str(datetime.datetime.fromtimestamp(os.path.getctime(filename))),
        # 수정시간을 타임 스탬프로 출력
        "mtime": str(datetime.datetime.fromtimestamp(os.path.getmtime(filename))),
        # 마지막 엑세스시간을 타임 스탬프로 출력
        "atime": str(datetime.datetime.fromtimestamp(os.path.getatime(filename))),
        # 파일크기
        "size": os.path.getsize(filename),
        "filepath": os.path.abspath(filename)
    }
    return json.dumps(json.loads(createReturn(val=item, code=200)), indent=2)

def openClusterJson():
    try:
        with open(json_file_path, 'r') as json_file:
            ret = json.load(json_file)
    except Exception as e:
        ret = createReturn(code=500, val='cluster.json read error')


    return ret

json_data = openClusterJson()
os_type = json_data["clusterConfig"]["type"]

"""
meta-data파일을 생성하는 함수

:param :hostname :str VM의 hostname
:return 없음
"""
def genMeta(hostname: str, instance_id=None):
    # with open('meta-data.tmpl', 'rt') as f:
    #     tmp_meta = f.read()
    # meta = tmp_meta.format(hostname=hostname)
    meta = {'instance-id': instance_id or hostname, 'local-hostname': hostname}
    with open(f'{tmpdir}/meta-data', 'wt') as f:
        f.write(yaml.dump(meta))


"""
network-config파일의 관리 네트워크 부분을 생성하는 함수

:param :mgmt_nic :str 가상머신의 관리 네트워크 NIC(bridge 이름이 아님)
:param :mgmt_ip :ip   가상머신의 관리 네트워크 IP
:param mgmt_prefix :int 가상머신의 관리네트워크 prefix( ex: 192.168.0.10/24 인경우 24 )
:param mgmt_gw :ip  가상머신 관리네트워크의 Gateway
:param dns :ip 가상머신의 dns
:return 없음
"""
def genManagement(mgmt_nic: str, mgmt_ip: str, mgmt_prefix: int, mgmt_gw: str, dns: str):
    yam = {'network': {'version': 1, 'config': []}}

    if mgmt_gw == None:
        if dns == None:
            yam['network']['config'] = [{'name': mgmt_nic,
                                 'subnets': [{'address': f'{mgmt_ip}/{mgmt_prefix}',
                                              'type': 'static'}],
                                 'type': 'physical'}]
        else:
            yam['network']['config'] = [{'name': mgmt_nic,
                                 'subnets': [{'address': f'{mgmt_ip}/{mgmt_prefix}',
                                              'dns_nameservers' : [dns],
                                              'type': 'static'}],
                                'type': 'physical'}]
    else:
        if dns == None:
            yam['network']['config'] = [{'name': mgmt_nic,
                                 'subnets': [{'address': f'{mgmt_ip}/{mgmt_prefix}',
                                              'gateway': mgmt_gw,
                                              'type': 'static'}],
                                 'type': 'physical'}]
        else:
            yam['network']['config'] = [{'name': mgmt_nic,
                                 'subnets': [{'address': f'{mgmt_ip}/{mgmt_prefix}',
                                              'dns_nameservers': [dns],
                                              'gateway': mgmt_gw,
                                              'type': 'static'}],
                                 'type': 'physical'}]
    """
    network:
      version: 1
      config:
        # Simple network adapter
        - type: physical
          name: <mgmt-nic>
          subnets:
            - type: static
              address: <mgmt-ip>/<mgmt-prefix>
              gateway: <mgmt-gw>
              dns_nameservers:
                - <dns>
        # 10G pair
        - type: physical
          name: <pn-nic>
          mtu: 9000
          subnets:
              - type: static
                address: <pn-ip>/24
        - type: physical
          name: <cn-nic>
          mtu: 9000
          subnets:
              - type: static
                address: <cn-ip>/24
    """
    # meta = tmp_meta.format(mgmt_nic=mgmt_nic, mgmt_ip=mgmt_ip, mgmt_prefix=mgmt_prefix, mgmt_gw=mgmt_gw, dns=dns)
    with open(f'{tmpdir}/network-config.mgmt', 'wt') as f:
        f.write(yaml.dump(yam))


def normalize_pubkey(key: str) -> str:
    """
    - pubkey에 들어올 수 있는 \r/\n을 제거하고 공백을 정규화합니다.
    - PyYAML 덤프 시 줄바꿈이 생기지 않도록 '한 줄'을 보장합니다.
    """
    if key is None:
        return ''

    # 개행 제거(중요) + 양끝 공백 제거
    normalized = key.replace('\r', '').replace('\n', ' ').strip()

    # 연속 공백을 1칸으로 정규화(중요)
    normalized = ' '.join(normalized.split())

    return normalized

"""
user-data파일을 사용하여 publickey와 privatekey, authorized_key, /etc/hosts를 생성하는 부분

:param :pubkeyfile :str    가상머신에 넣을 publickey 파일의 이름
:param :privkeyfile :str   가상머신에 넣을 privkey 파일의 이름
:param :hostsfile :str     가상머신에 넣을 hosts 파일의 이름
:return 없음
"""
def genUserFromFile(pubkeyfile: str, privkeyfile: str, hostsfile: str, vm_type: str):
    with open(pubkeyfile, 'rt') as f:
        pubkey = normalize_pubkey(f.read())
    with open(privkeyfile, 'rt') as f:
        privkey = f.read()
    with open(hostsfile, 'rt') as f:
        hosts = f.read()

    center_vm = vm_type in ('scvm', 'ccvm')
    glue = os_type in ('ablestack-hci', 'ablestack-hci-filesystem')
    operator_name = 'ablestack' if center_vm else 'ablecloud'
    initial_password = {'plain_text_passwd': 'Ablecloud1!'}
    if center_vm:
        # hashed_passwd updates accounts already present in the VM template.
        initial_password = {
            'hashed_passwd': ('$6$jMT49BzYvHtGS1FM$liVprsQnA/DOURPRmTIw7249eKT6fYe.GGkHDmAlI7dIXvYu'
                              'B2cR0Dj28dml1OkrLEqdP6M./fWGmiulOHMG30'),
        }
    operator = {'name': operator_name, 'groups': ['wheel'], 'lock_passwd': False,
                'ssh_authorized_keys': [pubkey], 'sudo': 'ALL=(ALL) NOPASSWD:ALL', **initial_password}
    if center_vm:
        operator.update(gecos=operator_name, shell='/bin/bash')

    users = []
    ssh_homes = [('root', '/root')]
    if glue:
        users.append({'name': 'ceph', 'homedir': '/var/lib/ceph', 'groups': ['wheel'],
                      'lock_passwd': False, 'plain_text_passwd': 'Ablecloud1!',
                      'ssh_authorized_keys': [pubkey], 'sudo': 'ALL=(ALL) NOPASSWD:ALL'})
        ssh_homes.append(('ceph', '/var/lib/ceph'))
        if vm_type == 'scvm':
            # Cephadm needs unattended SSH after the human passwords expire.
            users.append({'name': 'ablestack-cephadm', 'shell': '/bin/bash', 'lock_passwd': True,
                          'ssh_authorized_keys': [pubkey], 'sudo': 'ALL=(ALL) NOPASSWD:ALL'})
    root = {'name': 'root', 'lock_passwd': center_vm, 'ssh_authorized_keys': [pubkey]}
    if not center_vm:
        root.update(initial_password)
    users.extend([operator, root])
    ssh_homes.append((operator_name, f'/home/{operator_name}'))

    write_files = []
    for account, home in ssh_homes:
        for filename, key, mode in (('id_rsa.pub', pubkey, '0644'), ('id_rsa', privkey, '0600')):
            entry = {'encoding': 'base64', 'content': base64.encodebytes(key.encode()),
                     'owner': f'{account}:{account}', 'path': f'{home}/.ssh/{filename}', 'permissions': mode}
            if account == 'ablestack':
                entry['defer'] = True
            write_files.append(entry)
    write_files.append({'encoding': 'base64', 'content': base64.encodebytes(hosts.encode()),
                        'owner': 'root:root', 'path': '/etc/hosts', 'permissions': '0644'})
    if center_vm:
        with open(f'{pluginpath}/shell/host/vm-root-ssh.sh', 'rb') as script:
            write_files.append({'encoding': 'b64', 'content': base64.b64encode(script.read()).decode('ascii'),
                                'owner': 'root:root', 'path': '/usr/local/sbin/ablestack-vm-root-ssh',
                                'permissions': '0700'})
    yam = {'disable_root': False, 'ssh_pwauth': True, 'users': users, 'write_files': write_files}
    if center_vm:
        yam['ssh_deletekeys'] = True
        # users-groups only applies gecos when it creates a user.
        yam['bootcmd'] = [['cloud-init-per', 'instance', 'rename-operator', '/bin/sh', '-ec', """
if getent passwd ablecloud >/dev/null; then
    usermod -c ablestack -l ablestack -d /home/ablestack -m ablecloud
    if getent group ablecloud >/dev/null; then
        groupmod -n ablestack ablecloud
    fi
elif getent passwd ablestack >/dev/null; then
    usermod -c ablestack ablestack
fi
"""]]

    with open(f'{tmpdir}/user-data', 'wt') as f:
        f.write('#cloud-config\n')
        f.write(yaml.dump(yam).replace("\n\n", "\n"))


"""
ccvm용 네트워크설정(스토리지 네트워크 추가 없음)하는 부분

:param 없음
:return yaml 파일
"""
def ccvmGen(sn_nic:str, sn_ip:str, sn_prefix: int, sn_gw:str, sn_dns:str, deployment_id):
    with open(f'{tmpdir}/network-config.mgmt', 'rt') as f:
        yam = yaml.safe_load(f)

    if sn_nic is not None or sn_ip is not None or sn_prefix is not None or sn_gw is not None or sn_dns is not None:
            yam['network']['config'].append({'name': sn_nic,
                                            'subnets': [{'address': f'{sn_ip}/{sn_prefix}',
                                                        'gateway': sn_gw,
                                                        'dns_nameservers': [sn_dns],
                                                        'type': 'static'}],
                                            'type': 'physical'})
    with open(f'{tmpdir}/network-config', 'wt') as f:
        f.write(yaml.dump(yam))

    with open(f'{tmpdir}/user-data', 'rt') as f:
        yam2 = yaml.safe_load(f)
        yam2['write_files'].append({'path': '/etc/ablestack/ccvm-deployment-id', 'owner': 'root:root',
                                   'permissions': '0644', 'content': deployment_id + '\n'})
        with open(f'{pluginpath}/shell/host/security_patch.sh', 'rt') as security_patch_file:
            security_patch = security_patch_file.read()
        yam2['write_files'].append(
            {
                'encoding': 'base64',
                'content': base64.encodebytes(security_patch.encode()),
                'owner': 'root:root',
                'path': '/usr/local/sbin/security_patch.sh',
                'permissions': '0755'
            }
        )
        with open(f'{pluginpath}/shell/host/ccvm_bootstrap.sh', 'rt') as bootstrapfile:
            bootstrap = bootstrapfile.read()
        yam2['write_files'].append(
            {
                'encoding': 'base64',
                'content': base64.encodebytes(bootstrap.encode()),
                'owner': 'root:root',
                'path': '/root/bootstrap.sh',
                'permissions': '0777'
            }
        )
        with open(f'{pluginpath}/tools/properties/cluster.json', 'rt') as clusterjsonfile:
            cluster_json = clusterjsonfile.read()
        yam2['write_files'].append(
            {
                'encoding': 'base64',
                'content': base64.encodebytes(cluster_json.encode()),
                'owner': 'root:root',
                'path': '/etc/cluster.json',
                'permissions': '0600'
            }
        )
    # CCVM is managed through Cube Agent; do not expose a Cockpit listener.
    yam2['runcmd'] = [
        ['/usr/bin/systemctl', 'disable', '--now', 'cockpit.socket'],
        ['/usr/bin/systemctl', 'stop', 'cockpit.service'],
    ] + yam2.get('runcmd', [])
    yam2['runcmd'].extend([
        ['/bin/bash', '/usr/local/sbin/ablestack-vm-root-ssh'],
        ['/usr/bin/passwd', '--expire', 'ablestack'],
    ])
    with open(f'{tmpdir}/user-data', 'wt') as f:
        f.write('#cloud-config\n')
        f.write(yaml.dump(yam2).replace("\n\n", "\n"))

    return json.dumps(indent=4, obj=json.loads(createReturn(code=200, val=yam)))

"""
scvm용 네트워크설정(스토리지 네트워크 추가)하는 부분

:param :pn_nic :str  PN의 NIC 이름
:param :pn_ip  :str  PN의 IP
:param :cn_nic :str  CN의 NIC 이름
:param :cn_ip  :str  CN의 IP
:return yaml 파일
"""
def scvmGen(pn_nic=None, pn_ip=None, pn_prefix=24, cn_nic=None, cn_ip=None, cn_prefix=24, master=False,
            storage_bonds=None, storage_passthrough=False):
    with open(f'{tmpdir}/network-config.mgmt', 'rt') as f:
        yam = yaml.safe_load(f)

    networks = (('pn', pn_nic, f'{pn_ip}/{pn_prefix}'), ('cn', cn_nic, f'{cn_ip}/{cn_prefix}'))
    bonds = normalize_storage_bonds(storage_bonds) if storage_bonds is not None else None
    if bonds is None and not storage_passthrough:
        for _, nic, address in networks:
            yam['network']['config'].append({'mtu': 9000, 'name': nic,
                                             'subnets': [{'address': address, 'type': 'static'}],
                                             'type': 'physical'})

    with open(f'{tmpdir}/network-config', 'wt') as f:
        f.write(yaml.dump(yam))
    with open(f'{tmpdir}/user-data', 'rt') as f:
        yam2 = yaml.safe_load(f)
    # if master:
    #     yam2['bootcmd'].append(
    #         [f'/usr/bin/script', '-c', '/root/bootstrap.sh', 'bootstrap.log']
    #     )
    if os_type == "ablestack-hci" or os_type == "ablestack-hci-filesystem":
        with open(f'{pluginpath}/shell/host/scvm_bootstrap.sh', 'rt') as bootstrapfile:
            bootstrap = bootstrapfile.read()
            yam2['write_files'].append(
                {
                    'encoding': 'base64',
                    'content': base64.encodebytes(bootstrap.encode()),
                    'owner': 'root:root',
                    'path': '/root/bootstrap.sh',
                    'permissions': '0777'
                }
            )
        with open(f'{pluginpath}/shell/host/ipcorrector', 'rt') as ipcorrectorfile:
            ipcorrector = ipcorrectorfile.read()
            yam2['write_files'].append(
                {
                    'encoding': 'base64',
                    'content': base64.encodebytes(ipcorrector.encode()),
                    'owner': 'root:root',
                    'path': '/usr/local/bin/ipcorrector',
                    'permissions': '0777'
                }
            )
        with open(f'{pluginpath}/tools/properties/cluster.json', 'rt') as cluster_json_file:
            cluster_json = cluster_json_file.read()
            yam2['write_files'].append(
                {
                    'encoding': 'base64',
                    'content': base64.encodebytes(cluster_json.encode()),
                    'owner': 'root:root',
                    'path': f'{pluginpath}/tools/properties/cluster.json',
                    'permissions': '0600'
                }
            )
        with open(f'{pluginpath}/shell/host/security_patch.sh', 'rt') as security_patch_file:
            security_patch = security_patch_file.read()
            yam2['write_files'].append(
                {
                    'encoding': 'base64',
                    'content': base64.encodebytes(security_patch.encode()),
                    'owner': 'root:root',
                    'path': '/usr/local/sbin/security_patch.sh',
                    'permissions': '0755'
                }
            )
    # if maste
    elif os_type == "powerflex":
        with open(f'{pluginpath}/shell/host/scvm_pf_bootstrap.sh', 'rt') as bootstrapfile:
            bootstrap = bootstrapfile.read()
            yam2['write_files'].append(
                {
                    'encoding': 'base64',
                    'content': base64.encodebytes(bootstrap.encode()),
                    'owner': 'root:root',
                    'path': '/root/bootstrap.sh',
                    'permissions': '0777'
                }
            )
    yam2['runcmd'] = [
        ['/usr/bin/systemctl', 'enable', '--now', 'cockpit.socket'],
        ['/bin/bash', '/usr/local/sbin/ablestack-vm-root-ssh'],
        ['/usr/bin/passwd', '--expire', 'ablestack'],
    ]
    if bonds is not None:
        # NetworkManager profiles keep all bond options across cloud-init renderer versions.
        for role, _, address in networks:
            for profile_name, profile in bond_profiles(role, bonds[role], address):
                yam2['write_files'].append({'owner': 'root:root', 'permissions': '0600', 'encoding': 'b64',
                                            'path': f'/etc/NetworkManager/system-connections/ablestack-{profile_name}.nmconnection',
                                            'content': base64.b64encode(profile.encode()).decode('ascii')})
        yam2['write_files'].append({'owner': 'root:root', 'permissions': '0644', 'encoding': 'b64',
                                    'path': '/etc/udev/rules.d/71-ablestack-scvm-nics.rules',
                                    'content': base64.b64encode(pci_naming_rules().encode()).decode('ascii')})
        yam2['power_state'] = {'mode': 'reboot'}
    elif storage_passthrough:
        # Match the same guest PCI slots that libvirt assigned to the selected PN and CN devices.
        profile_paths = []
        activations = []
        for role, _, address in networks:
            profile_name, profile = passthrough_profile(role, address)
            path = f'/etc/NetworkManager/system-connections/{profile_name}.nmconnection'
            yam2['write_files'].append({'owner': 'root:root', 'permissions': '0600', 'encoding': 'b64',
                                        'path': path, 'content': base64.b64encode(profile.encode()).decode('ascii')})
            profile_paths.append(path)
            activations.append(['/usr/bin/nmcli', '--wait', '0', 'connection', 'up', 'id', profile_name])
        yam2['runcmd'][:0] = [['/usr/bin/nmcli', 'connection', 'load', *profile_paths], *activations]

    with open(f'{tmpdir}/user-data', 'wt') as f:
        f.write('#cloud-config\n')
        f.write(yaml.dump(yam2).replace("\n\n", "\n"))
    return json.dumps(indent=4, obj=json.loads(createReturn(code=200, val=yam)))

"""
gwvm용 네트워크설정(네트워크 추가 없음)하는 부분

:param 없음
:return yaml 파일
"""
def gwvmGen( sn_nic: str, sn_ip: str, sn_prefix: int):
    with open(f'{tmpdir}/network-config.mgmt', 'rt') as f:
        yam = yaml.load(f)

    if sn_nic is not None or sn_ip is not None or sn_prefix is not None :
        yam['network']['config'].append({'mtu': 9000, 'name': sn_nic,
                                        'subnets': [{'address': f'{sn_ip}/{sn_prefix}',
                                                    'type': 'static'}],
                                        'type': 'physical'})

    with open(f'{tmpdir}/network-config', 'wt') as f:
        f.write(yaml.dump(yam))

    with open(f'{tmpdir}/user-data', 'rt') as f:
        yam2 = yaml.load(f) # type: ignore
        with open(f'{pluginpath}/shell/host/gwvm_bootstrap.sh', 'rt') as bootstrapfile: # type: ignore
            bootstrap = bootstrapfile.read()
        yam2['write_files'].append(
            {
                'encoding': 'base64',
                'content': base64.encodebytes(bootstrap.encode()),
                'owner': 'root:root',
                'path': '/root/bootstrap.sh',
                'permissions': '0777'
            }
        )

    with open(f'{tmpdir}/user-data', 'wt') as f:
        f.write('#cloud-config\n')
        f.write(yaml.dump(yam2).replace("\n\n", "\n"))

    return json.dumps(indent=4, obj=json.loads(createReturn(code=200, val=yam)))

"""
pfmp용 네트워크설정(네트워크 추가 없음)하는 부분

:param 없음
:return yaml 파일
"""
def pfmpGen():
    with open(f'{tmpdir}/network-config.mgmt', 'rt') as f:
        yam = yaml.safe_load(f)
    with open(f'{tmpdir}/network-config', 'wt') as f:
        f.write(yaml.dump(yam))

    return json.dumps(indent=4, obj=json.loads(createReturn(code=200, val=yam)))
"""
cloudinit iso를 생성하는 스크립트입니다.

:param :iso-path    :str    출력할 iso 파일명
:param :hostname    :str    VM의 hostname
:param :mgmt-nic    :str    가상머신의 관리 네트워크 NIC(bridge 이름이 아님)
:param :mgmt-ip     :ip     가상머신의 관리 네트워크 IP
:param :mgmt-prefix :int    가상머신의 관리네트워크 prefix( ex: 192.168.0.10/24 인경우 24 )
:param :mgmt-gw     :ip     가상머신 관리네트워크의 Gateway
:param :dns         :ip     가상머신의 dns
:param :pubkey      :str    가상머신에 넣을 publickey 파일의 이름
:param :privkey     :str    가상머신의 넣을 privkey 파일의 이름
:param :hosts       :str    가상머신에 적용할 hosts 파일의 이름
:param :pn-nic      :str    PN의 NIC 이름      (scvm만)
:param :pn-ip       :ip     PN의 IP            (scvm만)
:param :cn-nic      :str    CN의 NIC 이름      (scvm만)
:param :cn-ip       :ip     CN의 IP            (scvm만)
ex)
/usr/bin/python3 /root/cockpit-plugin-ablestack/tools/cloudinit/gencloudinit.py --hostname scvm1 \
    --pubkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa.pub \
    --privkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa \
    --hosts /root/cockpit-plugin-ablestack/tools/cloudinit/hosts \
    --mgmt-nic=ens12 --mgmt-ip 10.10.14.150 --mgmt-prefix 16 --mgmt-gw 10.10.0.1 --dns 8.8.8.8 \
    --pn-nic ens13 --pn-ip 10.10.14.151 \
    --cn-nic ens14 --cn-ip 10.10.14.152 --iso-path scvm.iso scvm

/usr/bin/python3 /root/cockpit-plugin-ablestack/tools/cloudinit/gencloudinit.py --hostname ccvm \
    --pubkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa.pub \
    --privkey /root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa \
    --hosts /root/cockpit-plugin-ablestack/tools/cloudinit/hosts \
    --mgmt-nic=ens12 --mgmt-ip 10.10.14.150 --mgmt-prefix 16 --mgmt-gw 10.10.0.1 --dns 8.8.8.8 \
    [--sn-nic ens13 --sn-ip 10.10.14.151 --sn-prefix 16 --sn-gw 10.10.0.1] \
    --iso-path ccvm.iso ccvm

:return yaml 파일
"""
def attachNodeAgent(hostname, management_ip, management_interface=None):
    """Seed the unique, pre-enrolled VM identity before any remote bootstrap workflow."""
    from pathlib import Path
    sys.path.insert(0, "/usr/libexec/ablestack/node-agent")
    from config import load_config
    import cluster_enrollment

    config = load_config()
    bundle_path = config.get("bootstrap_bundles", {}).get(
        hostname, "/var/lib/ablestack/cube-agent/bundles/" + hostname)
    bundle = Path(bundle_path)
    if not (bundle / "agent.json").is_file():
        raise ValueError("Prepare a unique node-agent bootstrap bundle for VM " + hostname)
    bundle_config = json.loads((bundle / "agent.json").read_text())
    if bundle_config.get("listen") != management_ip:
        raise ValueError("VM management IP does not match its node-agent identity")
    profile_path = Path(pluginpath) / "tools/properties/cluster.json"
    profile_contents = profile_path.read_text()
    registration = cluster_enrollment.vm_registration_document(hostname, json.loads(profile_contents), bundle)
    bootstrap = Path(cluster_enrollment.__file__).with_name("bootstrap-vm.sh").read_bytes()
    with open(f'{tmpdir}/user-data', 'rt') as stream:
        data = yaml.safe_load(stream)
    files = ["agent.json", "ca.crt", "node.crt", "node.key"]
    # A cluster may have been prepared before the host RPM was upgraded. Keep its
    # certificates, but seed the current packaged agent rather than a stale bundle RPM.
    rpm_path = Path(cluster_enrollment.VM_RPM)
    if not rpm_path.is_file():
        rpm_path = bundle / "ablecube-agent.rpm"
    staging = "/var/lib/ablestack/cube-agent/enrollment/" + hostname
    data["bootcmd"] = [["install", "-d", "-m", "0700", "/var/lib/ablestack/cube-agent",
                        "/var/lib/ablestack/cube-agent/enrollment", staging]] + data.get("bootcmd", [])
    def add_file(path, content, permissions="0600"):
        # Replace a template's earlier entry so a writable legacy cluster.json cannot
        # override the trusted profile later in cc_write_files.
        data["write_files"] = [item for item in data.get("write_files", []) if item["path"] != path]
        data["write_files"].append({"path": path, "owner": "root:root", "permissions": permissions,
                                    "encoding": "base64", "content": base64.b64encode(content).decode("ascii")})
    for name in files:
        add_file(staging + "/" + name, (bundle / name).read_bytes())
    add_file(staging + "/ablecube-agent.rpm", rpm_path.read_bytes())
    policy = {"mode": "member", "node_id": hostname, "management_ip": management_ip,
              "management_interface": None, "enrollment_dir": staging, "manage_firewall": True}
    add_file(staging + "/install.json", (json.dumps(policy, indent=2) + "\n").encode())
    add_file(staging + "/bootstrap-vm.sh", bootstrap, "0700")
    properties = "/usr/share/cockpit/ablestack/tools/properties"
    add_file(properties + "/cluster.json", profile_contents.encode())
    add_file(properties + "/" + hostname + ".cube-agent.json", (json.dumps(registration, indent=2) + "\n").encode())
    # Fail the cloud-init run on package/certificate failures instead of letting a
    # later successful command hide the failure. Pending NIC setup is retried by systemd.
    data["runcmd"] = ["set -eu", ["/bin/sh", staging + "/bootstrap-vm.sh", staging]] + data.get("runcmd", [])
    with open(f'{tmpdir}/user-data', 'wt') as stream:
        stream.write('#cloud-config\n')
        stream.write(yaml.safe_dump(data))


def main(args):
    deployment_id = str(uuid.uuid4()) if args.type == 'ccvm' else None
    genMeta(hostname=args.hostname, instance_id=deployment_id)
    genUserFromFile(pubkeyfile=args.pubkey, privkeyfile=args.privkey, hostsfile=args.hosts, vm_type=args.type)

    genManagement(mgmt_nic=args.mgmt_nic, mgmt_ip=args.mgmt_ip, mgmt_prefix=args.mgmt_prefix, mgmt_gw=args.mgmt_gw,
                  dns=args.dns)
    """
    privkey='/root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa', hostname='test',
    pubkey='/root/cockpit-plugin-ablestack/tools/cloudinit/id_rsa.pub', type='ccvm'
    mgmt_nic=None, mgmt_ip=None, mgmt_prefix=None, mgmt_gw=None, dns=None,
    pn_nic=None, pn_ip=None, cn_nic=None, cn_ip=None,
    """
    if args.type == 'ccvm':
        ret = ccvmGen(sn_nic=args.sn_nic, sn_ip=args.sn_ip, sn_prefix=args.sn_prefix, sn_gw=args.sn_gw, sn_dns=args.sn_dns,
                      deployment_id=deployment_id)
    elif args.type == 'scvm':
        ret = scvmGen(pn_nic=args.pn_nic, pn_ip=args.pn_ip, pn_prefix=args.pn_prefix, cn_nic=args.cn_nic,
                      cn_ip=args.cn_ip, cn_prefix=args.cn_prefix, master=args.master, storage_bonds=args.storage_bonds,
                      storage_passthrough=args.storage_passthrough)
    elif args.type == 'gwvm':
        ret = gwvmGen(sn_nic=args.sn_nic, sn_ip=args.sn_ip, sn_prefix=args.sn_prefix)
    elif args.type == 'pfmp':
        ret = pfmpGen()

    attachNodeAgent(args.hostname, args.mgmt_ip, args.mgmt_nic)
    ret = genCloudInit(filename=args.iso_path)
    return ret


if __name__ == '__main__':
    args = argumentParser()
    tmpdir=tempfile.mkdtemp()
    ret = main(args)
    ret_t = json.loads(ret)
    ret_t['tmpdir']=tmpdir
    ret = json.dumps(ret_t)
    print(ret)
