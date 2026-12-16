'''
Copyright (c) 2021 ABLECLOUD Co. Ltd

이 파일은 pcs를 구성하고 시작, 정지 등의 기능을 수행할 수 있는 함수를 정의합니다.
최초 작성일 : 2021. 03. 19
'''

#!/usr/bin/python3
# -*- coding: utf-8 -*-

import argparse
import os
import subprocess
import sys
import json
import lxml

from ablestack import *
from sh import ErrorReturnCode, TimeoutException
from sh import pcs
from sh import systemctl
from bs4 import BeautifulSoup

'''
함수명 : parseArgs
이 함수는 python library argparse를 시용하여 함수를 실행될 때 필요한 파라미터를 입력받고 파싱하는 역할을 수행합니다.
예를들어 action을 요청하면 해당 action일 때 요구되는 파라미터를 입력받고 해당 코드를 수행합니다.
'''

def parseArgs():
    parser = argparse.ArgumentParser(description='Pacemaker cluster for Cloud Center VM',
                                     epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')

    parser.add_argument('action', choices=['auth', 'config', 'create', 'enable', 'disable', 'move', 'cleanup', 'status', 'remove', 'destroy', 'stop','sync','ccvm-status'], help='choose one of the actions')
    parser.add_argument('--cluster', metavar='name', type=str, help='The name of the cluster to be created')
    parser.add_argument('--hosts', metavar='name', type=str, nargs='*', help='Hostnames to form a cluster')
    parser.add_argument('--preauthenticated', action='store_true', help='Use the PCS host authentication established before cluster setup')
    parser.add_argument('--resource', metavar='name', type=str, help='The name of the resource to be created')
    parser.add_argument('--xml', metavar='name', type=str, help='Cloud Center VM\'s xml file PATH')
    parser.add_argument('--target', metavar='name', type=str, help='Target hostname to migrate Cloud Center VM')
    parser.add_argument('--time', metavar='name', type=str, help='Cluster Sync Mechanism of Cloud Center VM')
    return parser.parse_args()

'''
클래스명 : Pacemaker
이 클래스에는 pcs를 구성하거나 조작하기 위한 기능이 함수별로 정의되어 있습니다.
'''
class Pacemaker:
    # 함수명 : __init__
    # 주요 기능 : 클래스에서 사용하는 변수 초기화
    def __init__(self):
        self.cluster_name = None
        self.hostnames = []
        self.resource_name = None
        self.xml_path = None
        self.target_host = None
        self.time = None

    def authenticateHosts(self, *hostnames):
        if not hostnames:
            return 'PCS 인증을 확인할 호스트가 없습니다.'
        for host in hostnames:
            try:
                pcs('host', 'auth', '-u', 'hacluster', '-p', 'password', host, _timeout=30)
            except TimeoutException:
                return f'{host} 호스트의 PCS 인증 요청 시간이 초과되었습니다.'
            except ErrorReturnCode as error:
                # Classify command output without exposing the command or its arguments.
                detail = (error.stderr + error.stdout).decode('utf-8', 'replace').lower()
                if any(message in detail for message in ('unable to authenticate', 'invalid credentials', 'access denied')):
                    reason = 'hacluster 계정으로 인증하지 못했습니다.'
                elif any(message in detail for message in ('unable to communicate', 'unable to connect', 'connection refused')):
                    reason = 'pcsd 연결에 실패했습니다. TCP 2224 연결을 확인해 주세요.'
                else:
                    reason = 'PCS 인증 명령이 실패했습니다. 대상 호스트의 pcsd 로그를 확인해 주세요.'
                return f'{host} 호스트의 {reason}'
            except OSError:
                return f'{host} 호스트의 PCS 인증 명령을 실행할 수 없습니다.'
        return None

    # 함수명 : configCluster
    # 주요 기능 : pcs cluster 구성
    def configCluster(self, cluster_name, *hostnames, preauthenticated=False):
        self.cluster_name = cluster_name
        self.hostnames = hostnames

        if not preauthenticated:
            error = self.authenticateHosts(*self.hostnames)
            if error:
                ret = createReturn(code=500, val=error)
                print(ret)
                return ret
        pcs('cluster', 'setup', self.cluster_name, *self.hostnames)
        pcs('cluster', 'start', '--all')
        systemctl('enable', '--now', 'corosync.service')
        systemctl('enable', '--now', 'pacemaker.service')
        pcs('property', 'set', 'stonith-enabled=false')
        pcs('resource', 'defaults', 'update', 'resource-stickiness=1')

        ret_val = {'cluster name :':self.cluster_name, 'hosts': self.hostnames}
        ret = createReturn(code=200, val=ret_val)
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : createResource
    # 주요 기능 : pcs resource 생성
    def createResource(self, resource_name, xml_path):
        self.resource_name = resource_name
        self.xml_path = xml_path

        #pcs resource 생성 command
        pcs('resource', 'create', self.resource_name, 'VirtualDomain', 'hypervisor=qemu:///system',
        f'config={self.xml_path}', 'migration_transport=ssh',
        'meta', 'allow-migrate=true', 'priority=100',
        'op', 'start', 'timeout=120s',
        'op', 'stop', 'timeout=120s',
        'op', 'monitor', 'timeout=30', 'interval=10')

        ret_val = {'resource name :':self.resource_name, 'hypervisor':'qemu:///system', 'config':self.xml_path, 'migration_transport':'ssh'}
        ret = createReturn(code=200, val=ret_val)
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : enableResource
    # 주요 기능 : pcs resource 시작
    def enableResource(self, resource_name):
        self.resource_name = resource_name

        pcs('resource', 'cleanup', resource_name)
        pcs('resource', 'enable', self.resource_name)

        ret = createReturn(code=200, val='enable')
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : disableResource
    # 주요 기능 : pcs resource 정지
    def disableResource(self, resource_name):
        self.resource_name = resource_name

        pcs('resource', 'disable', self.resource_name)

        ret = createReturn(code=200, val='disable')
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : moveResource
    # 주요 기능 : pcs resource 이동(마이그레이션)
    def moveResource(self, resource_name, target_host):
        self.resource_name = resource_name
        self.target_host = target_host
        current_host = None

        xml = pcs('status', 'xml')
        soup = BeautifulSoup(xml, 'lxml')
        soup_nodes = soup.find('nodes').select('node')
        soup_resource = soup.select_one(f'#{self.resource_name}')

        # pcs resource가 실행 중인 경우
        if soup_resource['nodes_running_on'] == '1':
            current_host = soup.select_one(f'#{self.resource_name}').select_one("node")['name']

        if current_host == self.target_host:
            # print('현재 호스트로 마이그레이션 할 수 없습니다.')
            ret = createReturn(code=500, val='cannot be migrated to the same host.')
            print(json.dumps(json.loads(ret), indent=4))

            sys.exit(0)

        elif current_host == None:
            # print('정지 상태에서는 다른 호스트로 마이그레이션 할 수 없습니다.')
            ret = createReturn(code=501, val='Migration is not possible while stopped.')
            print(json.dumps(json.loads(ret), indent=4))

            sys.exit(0)

        else:
            pcs('resource', 'move', self.resource_name, self.target_host)

            ret_val = {'current host':current_host, 'target host':self.target_host}
            ret = createReturn(code=200, val=ret_val)
            print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : clenaupResource
    # 주요 기능 : pcs resource를 클린업 하는 기능 (pcs resoure 상태를 초기화)
    def cleanupResource(self, resource_name):
        self.resource_name = resource_name

        pcs('resource', 'cleanup', self.resource_name)
        pcs('stonith', 'history', 'cleanup')

        ret = createReturn(code=200, val='cleanup')
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : removeResource
    # 주요 기능 : 현재 resource를 삭제하는 기능
    def removeResource(self, resource_name):
        self.resource_name = resource_name

        try:
            pcs('resource', 'cleanup', self.resource_name)
            pcs('resource', 'disable', self.resource_name)
            pcs('resource', 'remove', self.resource_name)
            pcs('resource', 'refresh')

            ret = createReturn(code=200, val='remove')
            print(json.dumps(json.loads(ret), indent=4))

        except:
            ret = createReturn(code=400, val='resource not found.')
            print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : destroyCluster
    # 주요 기능 : 현재 cluster를 삭제하는 기능
    def destroyCluster(self):
        try:
            pcs('cluster', 'destroy', '--all')

            ret = createReturn(code=200, val='destroy')
            print(json.dumps(json.loads(ret), indent=4))
        except:
            ret = createReturn(code=400, val='cluster not found.')
            print(json.dumps(json.loads(ret), indent=4))

        return ret

    # 함수명 : stopCluster
    # 주요 기능 : 현재 cluster를 삭제하는 기능
    def stopCluster(self):
        try:
            pcs('cluster', 'stop', '--all')

            ret = createReturn(code=200, val='stop')
            print(json.dumps(json.loads(ret), indent=4))
        except:
            ret = createReturn(code=400, val='cluster not found.')
            print(json.dumps(json.loads(ret), indent=4))

        return ret
    # 함수명 : statusResource
    # 주요 기능 : 현재 resource의 클러스터 호스트 정보, resource 리소스 실행 여부, block이나 fail 상태 여부 등을 조회하는 기능
    #          이 기능은 두개 이상의 리소스를 가진 클러스터에서도 조회 할 수 있음
    def statusResource(self, resource_name):

        self.resource_name = resource_name

        resource = []
        res={}
        nodes = []
        node_list = []
        current_host = None

        try:
            xml = pcs('status', 'xml')
            soup = BeautifulSoup(xml, 'lxml')
            soup_nodes = soup.find('nodes').select('node')
            soup_resource = soup.select_one(f'#{self.resource_name}')
        except:
            ret = createReturn(code=400, val='cluster is not configured.')
            print(json.dumps(json.loads(ret), indent=4))
            sys.exit(0)

        try:
            if soup_resource['nodes_running_on'] == '1':
                current_host = soup.select_one(f'#{self.resource_name}').select_one("node")['name']
        except:
            ret = createReturn(code=400, val='resource not found.')
            print(json.dumps(json.loads(ret), indent=4))
            sys.exit(0)

        for soup_node in soup_nodes:
            node = {}
            node['host'] = soup_node['name']
            node['online'] = soup_node['online']
            node['resources_running'] = soup_node['resources_running']
            node['standby'] = soup_node['standby']
            node['standby_onfail'] = soup_node['standby_onfail']
            node['maintenance'] = soup_node['maintenance']
            node['pending'] = soup_node['pending']
            node['unclean'] = soup_node['unclean']
            node['shutdown'] = soup_node['shutdown']
            node['expected_up'] = soup_node['expected_up']
            node['is_dc'] = soup_node['is_dc']
            node['type'] = soup_node['type']
            nodes.append(node)

        for i in range(0, len(nodes)):
            clustered_hosts = nodes[i].get('host')
            node_list.append(clustered_hosts)

        res_active = res['active'] = soup_resource['active']
        res_blocked = res['blocked'] = soup_resource['blocked']
        res_failed = res['failed'] = soup_resource['failed']
        res_role = res['role'] = soup_resource['role']
        res['resource'] = soup_resource['id']
        resource.append(res)

        ret_val = {'clustered_host':node_list, 'nodes':nodes, 'started':current_host, 'role':res_role, 'active': res_active, 'blocked': res_blocked, 'failed': res_failed}
        ret = createReturn(code=200, val=ret_val)
        print(json.dumps(json.loads(ret), indent=4))

        return ret

    def clustersynctime(self, time):
        self.time = time

        try:
            pcs('cluster', 'config', 'update', 'totem', f'token={self.time}')

            ret = createReturn(code=200, val='Cloud VM Cluster Sync Mechanism Success')
            print(json.dumps(json.loads(ret), indent=4))
        except:
            ret = createReturn(code=400, val='Cloud VM Cluster Sync Mechanism Failed.')
            print(json.dumps(json.loads(ret), indent=4))

        return ret

    def ccvmStatus(self):
        try:
            result = subprocess.run(
                "virsh list --all | grep 'ccvm'",
                shell=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )

            if result.returncode != 0:
                message = 'The CloudCenter VM has not been created.'
                ret = createReturn(code=500, val=message)
            else:
                message = 'The CloudCenter virtual machine has been successfully created.'
                ret = createReturn(code=200, val=message)

        except Exception as e:
            message = f'Failed to check CloudCenter VM status: {str(e)}'
            ret = createReturn(code=500, val=message)

        print(json.dumps(json.loads(ret), indent=4))
        return ret
