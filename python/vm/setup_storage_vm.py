'''
Copyright (c) 2021 ABLECLOUD Co. Ltd
설명 : 스토리지센터 가상머신을 배포하는 프로그램
최초 작성일 : 2021. 03. 31
'''

#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import logging
import json
import sys
import os
import subprocess
from pathlib import Path
from xml.etree.ElementTree import ParseError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from deployment_progress import copy_image, progress

from ablestack import *
from sh import python3
from scvm_numa import check_numa_hugepages
from scvm_recovery import SCVM_IMAGE

def createArgumentParser():
    '''
    입력된 argument를 파싱하여 dictionary 처럼 사용하게 만들어 주는 parser를 생성하는 함수
    :return: argparse.ArgumentParser
    '''
    # 참조: https://docs.python.org/ko/3/library/argparse.html
    # 프로그램 설명
    parser = argparse.ArgumentParser(description='스토리지센터 가상머신을 배포하는 프로그램',
                                        epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™',
                                        usage='%(prog)s arguments')
    parser.add_argument('--missing-only', action='store_true')

    # 인자 추가: https://docs.python.org/ko/3/library/argparse.html#the-add-argument-method

    # output 민감도 추가(v갯수에 따라 output및 log가 많아짐):
    parser.add_argument('-v', '--verbose', action='count', default=0, help='increase output verbosity')

    # flag 추가(샘플임, 테스트용으로 json이 아닌 plain text로 출력하는 플래그 역할)
    parser.add_argument('-H', '--Human', action='store_const', dest='flag_readerble', const=True, help='Human readable')

    # Version 추가
    parser.add_argument('-V', '--Version', action='version', version='%(prog)s 1.0')

    return parser

json_file_path = pluginpath+"/tools/properties/cluster.json"

def openClusterJson():
    try:
        with open(json_file_path, 'r') as json_file:
            ret = json.load(json_file)
    except Exception as e:
        ret = createReturn(code=500, val='cluster.json read error')


    return ret

json_data = openClusterJson()
os_type = json_data["clusterConfig"]["type"]

def setupStorageVm(args):

    success_bool = True
    xml_path = Path(pluginpath) / "tools/vmconfig/scvm/scvm.xml"
    missing_only = getattr(args, 'missing_only', False)
    try:
        if missing_only:
            require_missing_scvm()
        check_numa_hugepages(xml_path)
    except (OSError, ValueError, KeyError, RuntimeError, ParseError) as error:
        return createReturn(code=500, val=f"SCVM 배포 조건을 확인하지 못했습니다. {error}")

    # 스토리지 가상머신용 qcow2 이미지 생성
    source = ('/var/lib/libvirt/images/powerflex-scvm-template.qcow2' if os_type == 'powerflex' else
              '/var/lib/libvirt/images/ablestack-template-back.qcow2')
    try:
        if missing_only and SCVM_IMAGE.exists():
            backup = SCVM_IMAGE.with_name(f"{SCVM_IMAGE.name}.before-redeploy-{os.getpid()}")
            os.link(SCVM_IMAGE, backup)
            progress(f"이전 SCVM 시스템 디스크를 보존했습니다. {backup}")
        copy_image(source, SCVM_IMAGE, 'SCVM 이미지 로컬 디스크 복사')
    except (OSError, RuntimeError, ValueError) as error:
        return createReturn(code=500, val='SCVM 이미지 복사 실패: ' + str(error))
    progress('SCVM 이미지 복사가 완료되었습니다. 파일 권한 설정과 가상머신 등록 및 시작을 진행합니다.')
    # scvm.qcow2 파일 권한 설정
    check_err = os.system("chmod 666 /var/lib/libvirt/images/scvm.qcow2")
    if check_err != 0 :
        success_bool = False

    # vmconfig/scvm 설정 파일 백업
    check_err = os.system("/usr/bin/cp -rf /usr/share/cockpit/ablestack/tools/vmconfig/ /usr/share/ablestack/")
    if check_err != 0 :
        success_bool = False

    try:
        if missing_only:
            require_missing_scvm()
        for command in (("define", str(xml_path)), ("start", "scvm"), ("autostart", "scvm")):
            subprocess.run(["virsh", *command], check=True, text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        return createReturn(code=500, val=f"SCVM {command[0]} 실패: {error.stderr.strip() or error}")
    except (OSError, RuntimeError) as error:
        return createReturn(code=500, val=f"SCVM을 시작하지 못했습니다. {error}")

    # 결과값 리턴
    if success_bool:
        return createReturn(code=200, val="storage center setup success")
    else:
        return createReturn(code=500, val="storage center setup fail")


def require_missing_scvm():
    names = subprocess.run(["virsh", "list", "--all", "--name"], text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if names.returncode:
        raise RuntimeError(names.stderr.strip() or "스토리지센터 VM 등록 상태를 확인하지 못했습니다.")
    if "scvm" in names.stdout.splitlines():
        raise RuntimeError("스토리지센터 VM이 이미 등록되어 있습니다.")

# Press the green button in the gutter to run the script.
if __name__ == '__main__':
    # parser 생성
    parser = createArgumentParser()
    # input 파싱
    args = parser.parse_args()

    verbose = (5 - args.verbose) * 10

    # 로깅을 위한 logger 생성, 모든 인자에 default 인자가 있음.
    logger = createLogger(verbosity=logging.CRITICAL, file_log_level=logging.ERROR, log_file='test.log')

    # 실제 로직 부분 호출 및 결과 출력
    ret = setupStorageVm(args)
    print(ret)
