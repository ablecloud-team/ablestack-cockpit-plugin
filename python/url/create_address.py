'''
Copyright (c) 2021 ABLECLOUD Co. Ltd

이 파일은 스토리지 및 클라우드 센터 관련 연결 주소를 생성하는 기능을 수행합니다.
최초 작성일 : 2021. 03. 19
'''
##!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import socket
import logging
import requests
import argparse
from subprocess import CalledProcessError, TimeoutExpired, check_output
from urllib.parse import urlsplit
from ablestack import *

json_file_path = pluginpath+"/tools/properties/cluster.json"
# 함수명 : createArgumentParser
# 주요 기능 : 입력된 argument를 파싱하여 dictionary 처럼 사용하게 만들어 주는 parser 생성
def createArgumentParser():

    tmp_parser = argparse.ArgumentParser(description='스토리지 및 클라우드 관련 연결 주소를 생성하는 프로그램',
                                         epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')

    tmp_parser.add_argument('action', choices=['cloudCenterVm', 'cloudCenter', "wallCenter", 'storageCenterVm', 'storageCenter'], help="Create storage and cloud center related connection addresses")
    tmp_parser.add_argument("-v", "--verbose", action='count', default=0, help="increase output verbosity")
    tmp_parser.add_argument("-H", "--Human", action='store_const', dest='H', const=True, help="Human readable")
    tmp_parser.add_argument("-V", "--Version", action='version', version="%(prog)s 1.0")

    return tmp_parser

def openClusterJson():
    try:
        with open(json_file_path, 'r') as json_file:
            ret = json.load(json_file)
    except Exception as e:
        ret = createReturn(code=500, val='cluster.json read error')


    return ret

json_data = openClusterJson()
os_type = json_data["clusterConfig"]["type"]

# 함수명 : cloudCenter
# 주요 기능 : 클라우드센터 및 가상머신 연결 주소 생성
def cloudCenter(action, H=False):

    ip = socket.gethostbyname('ccvm-mngt')

    if action == 'cloudCenter':
        try:
            # 클라우드센터
            value = f'https://{ip}:18443'
            # Probe the CCVM directly without ambient credentials. The browser handles
            # certificate validation when opening the address.
            with requests.Session() as session:
                session.trust_env = False
                with session.get(value, timeout=3, stream=True, verify=False, allow_redirects=False) as response:
                    response.raise_for_status()

        except requests.RequestException:
            return createReturn(code=500, val="클라우드센터 웹 서비스에 연결할 수 없습니다.\n클라우드센터 서비스 상태를 확인하거나 잠시 후 다시 시도해 주세요.")

    if H:
        return json.dumps(json.loads(createReturn(code=200, val=value, retname=action)), indent=4)

    return createReturn(code=200, val=value, retname=action)


# 함수명 : wallCenter
# 주요 기능 : Wall 모니터링 센터 연결 주소 생성
def wallCenter(action, H=False):

    ip = socket.gethostbyname('ccvm-mngt')
    value = f'https://{ip}:18081/login'

    if action == 'wallCenter':
        try:
            requests.get(value, verify=False, timeout=3)
        except requests.RequestException:
            return createReturn(code=500, val="모니터링센터 대시보드에 정상적으로 연결되지 않습니다. <br>Wall 모니터링센터 서비스 상태를 확인하거나, 잠시 후에 다시 시도해주십시오.")

    if H:
        return json.dumps(json.loads(createReturn(code=200, val=value, retname=action)), indent=4)

    return createReturn(code=200, val=value, retname=action)


# 함수명 : storageCenter
# 주요 기능 : 스토리지센터 및 가상머신 연결 주소 생성
def storageCenter(action, H=False):

    if action == 'storageCenter':
        try:
            if os_type in ("ablestack-hci", "ablestack-hci-filesystem"):
                mgr = json.loads(check_output(['ceph', 'mgr', 'dump', '--format', 'json'], text=True, timeout=10))
                active_mgr = mgr.get('active_name')
                dashboard = urlsplit((mgr.get('services') or {}).get('dashboard') or '')
                if not active_mgr or dashboard.scheme != 'https' or not dashboard.hostname:
                    return createReturn(code=500, val="스토리지센터 대시보드 주소를 확인할 수 없습니다.\nGlue 관리자와 대시보드 상태를 확인해 주세요.")

                host = active_mgr.split('.', 1)[0]
                ip = socket.gethostbyname(f'{host}-mngt')
                port = dashboard.port
                address = f'{ip}:{port}' if port is not None else ip
                # Glue API callers append paths such as /api/auth to this base URL.
                value = dashboard._replace(
                    netloc=address, path=dashboard.path.rstrip('/'), query='', fragment=''
                ).geturl()
            elif os_type == "powerflex":
                ip = json_data["clusterConfig"]["pfmp"]["ingress_ip"]
                value = 'https://'+ip
        except (OSError, CalledProcessError, TimeoutExpired, ValueError, KeyError):
            return createReturn(code=500, val="Glue 명령어 실행에 실패했습니다.<br>호스트의 Glue 설정 파일을 확인해 주세요.")

    else:
        # 스토리지센터 가상머신
        if os_type == "powerflex":
            ip = json_data["clusterConfig"]["pfmp"]["ingress_ip"]
            value = 'https://'+ip
        else:
            ip = socket.gethostbyname('scvm-mngt')
            value = 'https://'+ip+':19090'

    if H:
        return json.dumps(json.loads(createReturn(code=200, val=value, retname=action)), indent=4)

    return createReturn(code=200, val=value, retname=action)


# 함수명 : createAddressAction
# 주요 기능 : 파라미터에 따른 함수 호출
def createAddressAction(action, H):

    if action == 'cloudCenterVm':
        return cloudCenter(action, H=H)

    elif action == 'cloudCenter':
        return cloudCenter(action, H=H)

    elif action == 'wallCenter':
        return wallCenter(action, H=H)

    elif action == 'storageCenter':
        return storageCenter(action, H=H)

    else:
        return storageCenter(action, H=H)


if __name__ == '__main__':

    parser = createArgumentParser()
    args = parser.parse_args()
    verbose = (5 - args.verbose) * 10

    # 로깅을 위한 logger 생성, 모든 인자에 default 인자가 있음.
    logger = createLogger(verbosity=logging.CRITICAL, file_log_level=logging.ERROR, log_file='test.log')

    # 실제 로직 부분 호출 및 결과 출력
    ret = createAddressAction(args.action, H=args.H)
    print(ret)
