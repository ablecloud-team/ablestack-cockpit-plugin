#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import logging
from pathlib import Path
import re
import sys

from ablestack import *
import sh
import os
nmcli_cmd=sh.Command('/usr/bin/nmcli')
ethtool=sh.Command('/usr/sbin/ethtool')

env=os.environ.copy()
env['LANG']="en_US.utf-8"
env['LANGUAGE']="en"
def createArgumentParser():
    """
    입력된 argument를 파싱하여 dictionary 처럼 사용하게 만들어 주는 parser를 생성하는 함수

    :return: argparse.ArgumentParser
    """
    # 참조: https://docs.python.org/ko/3/library/argparse.html
    # 프로그램 설명
    tmp_parser = argparse.ArgumentParser(description='NIC 목록을 출력하는 프로그',
                                         epilog='copyrightⓒ 2021 All rights reserved by ABLECLOUD™')

    # 인자 추가: https://docs.python.org/ko/3/library/argparse.html#the-add-argument-method

    # 선택지 추가(동작 선택)
    tmp_parser.add_argument('action', choices=['list', ], help="nic action")


    # output 민감도 추가(v갯수에 따라 output및 log가 많아짐)
    tmp_parser.add_argument("-v", "--verbose", action='count', default=0,
                            help="increase output verbosity")

    # flag 추가(샘플임, 테스트용으로 json이 아닌 plain text로 출력하는 플래그 역할)
    tmp_parser.add_argument("-H", "--Human", action='store_const',
                            dest='H', const=True,
                            help="Human readable")

    # Version 추가
    tmp_parser.add_argument("-V", "--Version", action='version',
                            version="%(prog)s 1.0")
    return tmp_parser


def getNicLinkInfo(device):
    """Report carrier state and negotiated or supported link speed."""
    try:
        output = ethtool(device, _env=dict(env, LC_ALL='C'), _timeout=3)
    except (sh.ErrorReturnCode, sh.TimeoutException, OSError) as error:
        logger.warning('Unable to read link state for %s: %s', device, error)
        return {'STATE': 'unknown'}

    fields = {}
    supported_modes = []
    reading_modes = False
    for line in output.splitlines():
        field, separator, value = line.partition(':')
        if separator:
            field = field.strip()
            fields[field] = value.strip()
            reading_modes = field == 'Supported link modes'
        if reading_modes:
            supported_modes.extend((value if separator else line).split())

    carrier = fields.get('Link detected', '').partition(' ')[0]
    state = {'yes': 'connected', 'no': 'disconnected'}.get(carrier, 'unknown')
    info = {'STATE': state}
    speed = re.fullmatch(r'([1-9][0-9]*)Mb/s', fields.get('Speed', ''))
    maximum = max((int(mode.split('base', 1)[0]) for mode in supported_modes
                   if re.fullmatch(r'[1-9][0-9]*base\S+/(?:Full|Half)', mode)), default=0)
    if speed:
        info['SPEED'] = formatNicSpeed(int(speed[1]))
    elif maximum:
        info['SPEED'] = f'최대 {formatNicSpeed(maximum)}'
    return info


def formatNicSpeed(mbps):
    return f'{mbps / 1000:g}G' if mbps >= 1000 else f'{mbps}M'


def listNetworkInterface(H=False):
    # output = nmcli_cmd('-c', 'no', '-f', 'TYPE,ACTIVE,DEVICE,STATE,SLAVE', 'con', 'show')
    # output = nmcli_cmd('-c', 'no', '-f', 'ALL', 'con', 'show')
    # outputs = output.splitlines()
    #for out in outputs:
    #    print(out.split())

    output = nmcli_cmd('-c', 'no', '-f', 'DEVICE,TYPE,STATE,CON-PATH', 'device', _env=env)
    logger.debug(output)
    outputs = output.splitlines()
    fields = outputs[0].split()
    bridges=[]
    others=[]
    ethernets = []
    for out in outputs[1:]:
        fs = out.split()
        item={}
        for i in range(0,3):
            item[fields[i]] = fs[i]
        item[fields[-1]] = fs[-1]
        if 'bridge' in item['TYPE'] or 'ether' in item['TYPE']:
            try:
                item['MAC'] = (Path('/sys/class/net') / item['DEVICE'] / 'address').read_text().strip()
            except OSError:
                pass
        if 'bridge' in item['TYPE']:
            bridges.append(item)
        elif 'ether' in item['TYPE']:
            item.update(getNicLinkInfo(item['DEVICE']))
            fin = ethtool(i=item['DEVICE']).splitlines()
            for line in fin:
                if "bus-info" in line:
                    item['PCI']=line.split(' ')[1]
                elif "driver" in line:
                    item['DRIVER']=line.split(' ')[1]
            ethernets.append(item)
        else:
            others.append(item)
    item = {
        'bridges': bridges,
        'ethernets': ethernets,
        'others': others
    }
    if H:
        return json.dumps(indent=4, obj=json.loads(createReturn(code=200, val=item)))
    return createReturn(code=200, val=item)


def nicAction(action, H):
    if action == 'list':
        return listNetworkInterface(H=H)


if __name__ == '__main__':
    parser = createArgumentParser()
    args = parser.parse_args()
    verbose = (5 - args.verbose) * 10

    # 로깅을 위한 logger 생성, 모든 인자에 default 인자가 있음.
    logger = createLogger(verbosity=logging.CRITICAL, file_log_level=logging.ERROR)

    # 실제 로직 부분 호출 및 결과 출력
    ret = nicAction(args.action, H=args.H)
    print(ret)
