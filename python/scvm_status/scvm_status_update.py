# Copyright (c) 2021 ABLECLOUD Co. Ltd

# 스토리지센터 가상머신 상태 변경을 위한 파일입니다.
# 최초 작성일 : 2021. 03. 19
import sys
import argparse
import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from xml.etree.ElementTree import ParseError
from subprocess import check_output
from subprocess import call
from ablestack import *

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vm"))
from scvm_numa import parse_domain, reserve_scvm_hugepages, resize_scvm_domain, write_domain
from scvm_recovery import saved_scvm_xml

env=os.environ.copy()
env['LANG']="en_US.utf-8"
env['LANGUAGE']="en"

'''
함수명 : parseArgs
이 함수는 python library argparse를 시용하여 함수를 실행될 때 필요한 파라미터를 입력받고 파싱하는 역할을 수행합니다.
예를들어 action을 요청하면 해당 action일 때 요구되는 파라미터를 입력받고 해당 코드를 수행합니다.
'''
def parseArgs():
    parser = argparse.ArgumentParser(description='Storage Center VM action ', epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')    
    parser.add_argument('action', choices=['start', 'stop', 'delete', 'resource', 'restore'], help="Storage Center VM action")
    ''' cpu parameter 값 '''
    parser.add_argument('-c', '--cpu', metavar='[cpu cores]', type=int, help='input Value to cpu cores')
    ''' memory parameter 값 '''
    parser.add_argument('-m', '--memory', metavar='[memory gb]', type=int, help='input Value to memory GB')
    '''output 민감도 추가(v갯수에 따라 output및 log가 많아짐)'''
    parser.add_argument("-v", "--verbose", action='count', default=0, help="increase output verbosity")
    '''flag 추가(샘플임, 테스트용으로 json이 아닌 plain text로 출력하는 플래그 역할)'''
    parser.add_argument("-H", "--Human", action='store_const', dest='H', const=True, help="Human readable")
    '''Version 추가'''
    parser.add_argument("-V", "--Version", action='version', version="%(prog)s 1.0")
    return parser.parse_args()

'''
함수명 : startStorageVM
주요 기능 : 스토리지 VM 시작 
'''
def virsh(*args):
    result = subprocess.run(["virsh", *args], text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env={**os.environ, "LC_ALL": "C"})
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"virsh {args[0]} 명령이 실패했습니다.")
    return result.stdout


def startStorageVM():
    try:
        domain = parse_domain(virsh("dumpxml", "--inactive", "scvm"))
        with reserve_scvm_hugepages(domain):
            virsh("start", "scvm")
        ret = createReturn(code=200, val=True, retname="Storage Center VM Start")
    except (OSError, ValueError, KeyError, RuntimeError, ParseError) as error:
        ret = createReturn(code=500, val=str(error), retname="Storage Center VM Start Error")
    return print(json.dumps(json.loads(ret), indent=4))

'''
함수명 : stopStorageVM
주요 기능 : 스토리지 VM 정지
'''
def stopStorageVM():        
    try:
        '''스토리지 가상머신 정지 명령 후 리턴값 0은 정상, 아닐경우 비정상'''
        rc = call(['virsh shutdown scvm'], universal_newlines=True, shell=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)          
        if rc == 0:
            while True:   
                output = check_output(["virsh domstate scvm"], universal_newlines=True, shell=True, env=env)
                if output.strip() == "shut off" :
                    break;                
            retVal = True
            retCode = 200
        else :
            retVal = False
            retCode = 500
        ret = createReturn(code=retCode, val=retVal, retname='Storage Center VM Stop')
    except Exception as e:
        ret = createReturn(code=retCode, val='virsh shutdown error', retname='Storage Center VM Stop Error')
    return print(json.dumps(json.loads(ret), indent=4))
    
'''
함수명 : deleteStorageVM
주요 기능 : 스토리지 VM 삭제
'''
def scvm_is_defined():
    return "scvm" in virsh("list", "--all", "--name").splitlines()


def deleteStorageVM():
    try:
        if not scvm_is_defined():
            raise ValueError("삭제할 스토리지센터 VM이 없습니다.")
        require_stopped_scvm()
        xml = virsh("dumpxml", "--inactive", "scvm")
        directory = Path(pluginpath) / "tools/vmconfig/scvm"
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            path = Path(temporary) / "scvm.xml"
            path.write_text(xml, encoding="utf-8")
            path.replace(directory / "scvm.xml")
        virsh("undefine", "scvm", "--keep-nvram")
        if scvm_is_defined():
            raise RuntimeError("스토리지센터 VM 등록이 남아 있습니다.")
        ret = createReturn(code=200, val=True, retname="Storage Center VM Delete")
    except (OSError, ValueError, RuntimeError) as error:
        ret = createReturn(code=500, val=str(error), retname="Storage Center VM Delete Error")
    return print(json.dumps(json.loads(ret), indent=4))


def restoreStorageVM():
    defined = False
    try:
        if scvm_is_defined():
            raise ValueError("스토리지센터 VM이 이미 등록되어 있습니다.")
        saved_xml = saved_scvm_xml(pluginpath)
        if saved_xml is None:
            ret = createReturn(code=200, val={"restore_available": False}, retname="Storage Center VM Restore")
            return print(json.dumps(json.loads(ret), indent=4))
        domain = parse_domain(saved_xml.read_text(encoding="utf-8"))
        with reserve_scvm_hugepages(domain):
            if scvm_is_defined():
                raise ValueError("스토리지센터 VM이 이미 등록되어 있습니다.")
            virsh("define", "--validate", str(saved_xml))
            defined = True
            virsh("autostart", "scvm")
            virsh("start", "scvm")
        ret = createReturn(code=200, val=True, retname="Storage Center VM Restore")
    except (OSError, ValueError, KeyError, RuntimeError, ParseError) as error:
        detail = str(error)
        if defined:
            try:
                if virsh("domstate", "scvm").strip() == "shut off":
                    virsh("undefine", "scvm", "--keep-nvram")
            except (OSError, RuntimeError) as rollback:
                detail += f" VM 등록을 되돌리지 못했습니다. {rollback}"
        ret = createReturn(code=500, val=detail, retname="Storage Center VM Restore Error")
    return print(json.dumps(json.loads(ret), indent=4))

'''
함수명 : updateStorageVM
주요 기능 : 스토리지 VM 자원변경
'''
def require_stopped_scvm():
    if virsh("domstate", "scvm").strip() != "shut off":
        raise ValueError("스토리지센터 VM을 정지한 뒤 다시 시도해 주세요.")


def updateStorageVM(cpu, memory):
    try:
        require_stopped_scvm()
        domain = parse_domain(virsh("dumpxml", "--inactive", "scvm"))
        placement = resize_scvm_domain(domain, cpu, memory)
        with tempfile.TemporaryDirectory(prefix="ablestack-scvm-resource-") as directory:
            candidate = Path(directory) / "scvm.xml"
            write_domain(domain, candidate)
            with reserve_scvm_hugepages(domain) as pages:
                require_stopped_scvm()
                virsh("define", "--validate", str(candidate))
        ret = createReturn(code=200, val={**placement, **pages}, retname="Storage Center VM UPDATE")
    except (OSError, ValueError, KeyError, RuntimeError, ParseError) as error:
        ret = createReturn(code=500, val=str(error), retname="Storage Center VM UPDATE Error")
    return print(json.dumps(json.loads(ret), indent=4))

if __name__ == '__main__':
    '''parser 생성'''
    args = parseArgs()
    verbose = (5 - args.verbose) * 10

    '''로깅을 위한 logger 생성, 모든 인자에 default 인자가 있음.'''
    '''logger = createLogger(verbosity=logging.CRITICAL, file_log_level=logging.ERROR, log_file='test.log')'''

    if args.action == 'start':
        '''스토리지 가상머신 시작 요청'''
        startStorageVM();    
    elif args.action == 'stop':
        '''스토리지 가상머신 정지 요청'''
        stopStorageVM();
    elif args.action == 'delete':
        '''스토리지 가상머신 삭제 요청'''
        deleteStorageVM();
    elif args.action == 'restore':
        restoreStorageVM()
    elif args.action == 'resource':
        '''스토리지 가상머신 자원변경 요청'''
        updateStorageVM(args.cpu, args.memory); 
    '''print(ret)'''