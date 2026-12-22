#!/usr/bin/env bash
#########################################
#Copyright (c) 2025 ABLECLOUD Co. Ltd.
#
#Multipath를 모든 호스트끼리 동기화를 하기 위한 쉘 스크립트
#최초작성자 : 정민철 주임
#최초작성일 : 2025-01-08
#########################################
set -ex

hosts=$(grep -w "hostname" /usr/share/cockpit/ablestack/tools/properties/cluster.json | awk '{print $2}' | tr -d '",')

if [ $1 = "sync" ]
then
    for host in $hosts
    do
        # 처음 Mpath 활성화 하여 파일듣 가져오기
        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no "$host" 'for host in /sys/class/scsi_host/*; do echo "- - -" > "$host/scan"; done'
        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host mpathconf --enable
        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host systemctl enable --now multipathd

        sleep 1
        # 처음 셋팅된 mpath 삭제
        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host systemctl stop multipathd.socket
        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host multipath -F

        sleep 1
        # 1번에 있는 binding, wwn 을 나머지 노드에 복사
        /usr/libexec/ablestack/node-copy /etc/multipath/bindings /etc/multipath/wwids $host:/etc/multipath/

        /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host systemctl restart multipathd
        /usr/libexec/ablestack/node-remote "$host" 'udevadm settle --timeout=30 && python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py registered'
    done
elif [ $1 = "rescan" ]
then
    for host in $hosts
    do
        /usr/libexec/ablestack/node-remote "$host" 'python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py scan'
    done
fi
