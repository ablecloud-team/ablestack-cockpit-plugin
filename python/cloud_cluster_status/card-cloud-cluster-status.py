'''
Copyright (c) 2021 ABLECLOUD Co. Ltd
이 파일은 스토리지 및 클라우드 센터 관련 연결 주소를 생성하는 기능을 수행합니다.
최초 작성일 : 2021. 03. 30
'''
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import argparse
import json
import ipaddress
import socket
from pathlib import Path
import logging
import sh
import subprocess
import xml.etree.ElementTree as ET

from subprocess import check_output
from ablestack import *

# 함수명 : parseArgs
# 주요기능 : 입련된 argument를 파싱하여 dictionary처럼 사용하게 만들어 주는 parser 생성
def parseArgs():

    parser = argparse.ArgumentParser(description='Card Cloud Cluster Status',
                                     epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')

    parser.add_argument('action', choices=['pcsDetail', 'infrastructureDetail', 'pcsStart', 'pcsStop', 'pcsCleanup', 'pcsMigration', 'pcsDestroy'])
    parser.add_argument('--purge', type=str,  help='Purge Cloud Center VM')
    parser.add_argument('--target', metavar='name', type=str, help='Target hostname to migrate Cloud Center VM')
    parser.add_argument('--storage-only', action='store_true', help='Report the local storage cluster independently of the CCVM')

    return parser.parse_args()

# 함수명 : pcsDetail
# 주요기능 : pcs 클러스터의 상세정보를 조회
def pcsDetail():
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","status", "--resource", "cloudcenter_res")
    except Exception as e:
        ret = createReturn(code=500, val='ERROR')


    return ret


def xml_flag(element, field):
    value = element.get(field, '') if element is not None else ''
    return {'true': True, 'false': False}.get(value.lower())


def read_host_profile():
    try:
        path = Path(pluginpath) / 'tools/properties/cluster.json'
        profile = json.loads(path.read_text()).get('clusterConfig')
        return profile if isinstance(profile, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def node_display(name, profile):
    hosts = profile.get('hosts')
    if not isinstance(hosts, list):
        hosts = []
    row = next((host for host in hosts if isinstance(host, dict)
                and name in (host.get('hostname'), host.get('ablecube'), host.get('ablecubePn'))), {})
    try:
        address = str(ipaddress.ip_address(name))
    except ValueError:
        pcs = profile.get('pcsCluster')
        pcs_addresses = pcs.values() if isinstance(pcs, dict) else ()
        address = next((ip for ip in (row.get('ablecube'), row.get('ablecubePn')) if ip and ip in pcs_addresses), '')
    return {'hostname': row.get('hostname') or name, 'ip': address or ''}


def service_states():
    units = ('pacemaker.service', 'corosync.service')
    try:
        status = subprocess.run(
            ['systemctl', 'show', '--property=Id', '--property=ActiveState', *units],
            capture_output=True, text=True, timeout=3, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    states = {}
    for block in status.stdout.strip().split('\n\n'):
        properties = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        unit = properties.get('Id')
        if unit in units:
            states[unit.removesuffix('.service')] = properties.get('ActiveState', '')
    return states


def fencing_detail(root):
    devices = []
    for resource in root.findall('./resources//resource'):
        agent = resource.get('resource_agent', '')
        name = resource.get('id', '')
        if name and agent.startswith('stonith:'):
            role = resource.get('role', '')
            if xml_flag(resource, 'failed'):
                role = 'Failed'
            elif xml_flag(resource, 'blocked'):
                role = 'Blocked'
            running_nodes = list(dict.fromkeys(node.get('name') for node in resource.findall('./node')
                                               if node.get('name')))
            devices.append({'name': name, 'agent': agent.removeprefix('stonith:'), 'role': role,
                            'running_nodes': running_nodes})
    return {'enabled': xml_flag(root.find('./summary/cluster_options'), 'stonith-enabled'),
            'devices': devices}


def infrastructureDetail(storage_only=False):
    """Return Pacemaker infrastructure health from ``pcs status xml``."""
    try:
        status_result = subprocess.run(
            ['pcs', 'status', 'xml'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
            check=False,
        )
        status_xml = status_result.stdout
        if status_result.returncode != 0 or not status_xml.strip():
            return createReturn(code=400, val='cluster is not configured.')

        root = ET.fromstring(status_xml)
        node_elements = root.findall('./nodes/node')
        if not node_elements:
            return createReturn(code=400, val='cluster is not configured.')

        stack = root.find('./summary/stack')
        current_dc = root.find('./summary/current_dc')
        pacemaker_running = stack is not None and stack.get('pacemakerd-state') == 'running'
        corosync_running = stack is not None and stack.get('type') == 'corosync'
        resource = None if storage_only else root.find(".//resource[@id='cloudcenter_res']")
        ccvm_role = resource.get('role', '') if resource is not None else ''
        resource_started = ccvm_role == 'Started'
        resource_node = resource.find('./node') if resource is not None else None
        ccvm_running_node = resource_node.get('name', '') if resource_node is not None else ''

        profile = read_host_profile()
        nodes = []
        online_nodes = []
        offline_nodes = []
        for node_element in node_elements:
            node = node_element.get('name', '')
            if not node:
                continue
            # XML에서 명시적으로 offline인 노드만 오프라인으로 표시한다.
            is_online = node_element.get('online') != 'false'
            if is_online:
                online_nodes.append(node)
            else:
                offline_nodes.append(node)
            nodes.append({'name': node, 'online': is_online, **node_display(node, profile)})

        if offline_nodes:
            health = 'warn'
            if not online_nodes:
                message = '전체 노드가 오프라인 상태입니다.'
            else:
                message = f"{', '.join(offline_nodes)} 노드가 오프라인 상태입니다."
        elif not pacemaker_running or not corosync_running:
            health = 'err'
            message = 'Pacemaker 또는 Corosync 서비스가 비정상입니다.'
        elif not storage_only and not resource_started:
            health = 'warn'
            message = 'cloudcenter_res가 Started 상태가 아닙니다.'
        else:
            health = 'ok'
            message = '인프라 클러스터가 정상입니다.'

        ret_val = {
            'health': health,
            'message': message,
            'nodes': nodes,
            'online_nodes': online_nodes,
            'offline_nodes': offline_nodes,
            'resource_started': resource_started,
            'ccvm_role': ccvm_role,
            'ccvm_running_node': ccvm_running_node,
            'current_dc': current_dc.get('name', '') if current_dc is not None else '',
            'services': service_states(),
            'status_node': socket.gethostname(),
            'fencing': fencing_detail(root),
        }
        return createReturn(code=200, val=ret_val)
    except (OSError, ValueError, TypeError, json.JSONDecodeError, ET.ParseError, subprocess.TimeoutExpired):
        return createReturn(code=500, val='infrastructure cluster status check failed.')

def pcsStart():
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","enable", "--resource", "cloudcenter_res")
        while True:
            retPcsStatusJson = json.loads(sh.python3(pluginpath + "/python/pcs/main.py","status", "--resource", "cloudcenter_res"))
            if retPcsStatusJson['val']['role'] == 'Started':
                break
    except Exception as e:
        ret = createReturn(code=500, val='ERROR')

    return ret

# 함수명 : pcsStop
# 주요기능 : pcs 클러스터를 정지
def pcsStop():
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","disable", "--resource", "cloudcenter_res")
        while True:
            retPcsStatusJson = json.loads(sh.python3(pluginpath + "/python/pcs/main.py","status", "--resource", "cloudcenter_res"))
            if retPcsStatusJson['val']['role'] == 'Stopped':
                break
    except Exception as e:
        ret = createReturn(code=500, val='ERROR')

    return ret

# 함수명 : pcsCleanup
# 주요기능 : pcs 클러스터를 클린업
def pcsCleanup():
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","cleanup", "--resource", "cloudcenter_res")
    except Exception as e:
        ret = createReturn(code=500, val='ERROR')


    return ret

# 함수명 : pcsCleanup
# 주요기능 : pcs 클러스터에서 운영중인 CloudCenter VM을 입력반은 호스트로 마이그레이션
def pcsMigration():
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","move", "--resource", "cloudcenter_res", "--target",  args.target)
        while True:
            retPcsStatusJson = json.loads(sh.python3(pluginpath + "/python/pcs/main.py","status", "--resource", "cloudcenter_res"))
            if retPcsStatusJson['val']['role'] == 'Started':
                break
        sh.python3(pluginpath + "/python/pcs/main.py","cleanup", "--resource", "cloudcenter_res")
    except Exception as e:
        ret = createReturn(code=500, val='ERROR')

    return ret

def pcsDestroy(purge):
    try:
        ret = sh.python3(pluginpath + "/python/pcs/main.py","remove", "--resource", "cloudcenter_res")
        if purge == "true":
            os.system("rm -rf /mnt/glue-gfs/ccvm*")

    except Exception as e:
        ret = createReturn(code=500, val='ERROR')

    return ret


if __name__ == '__main__':

    # parser 생성
    args = parseArgs()
    # 파라미터에 따른 함수 호출
    if args.action == 'pcsDetail':
        ret = pcsDetail()
        print(ret)
    elif args.action == 'infrastructureDetail':
        ret = infrastructureDetail(storage_only=args.storage_only)
        print(ret)
    elif args.action == 'pcsStart':
        ret = pcsStart()
        print(ret)
    elif args.action == 'pcsStop':
        ret = pcsStop()
        print(ret)
    elif args.action == 'pcsCleanup':
        ret = pcsCleanup()
        print(ret)
    elif args.action == 'pcsMigration':
        ret = pcsMigration()
        print(ret)
    elif args.action == 'pcsDestroy':
        ret = pcsDestroy(args.purge)
        print(ret)
