# GFS2 공유 LUN의 writesame 정책

Cockpit은 관리 대상 GFS2의 SCSI LUN을 WWID로 식별합니다. 각 Cube의 실제 SCSI 경로가 모두 FC이고, 각 경로에서 VPD 페이지 `0xb2`의 `LBPWS=1`, `LBPRZ=1`과 양수인 `write_zeroes_max_bytes`가 확인되면 해당 WWID에 `zeroing_mode=writesame_16_unmap`을 적용합니다. 커널이 페이지 `0xb2`를 sysfs에 제공하지 않으면 RPM 의존 패키지 `sg3_utils`의 `sg_vpd`로 조회합니다. FC 지원을 확인할 수 없거나 호스트 간 목표 모드가 다르면 변경 전에 중단합니다. 비FC SCSI LUN은 기존 `writesame` 정책을 사용합니다. [이슈 #539](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/539)

신규 구성과 LUN 증설은 전 호스트에서 정책 검증이 끝난 뒤 파티션과 LVM을 변경합니다. 증설은 기존 VG의 PV와 신규 LUN을 함께 확인합니다. 일반 SCSI 재검색은 이미 등록된 LUN에 정책을 다시 적용합니다. 선택한 GFS2 재검색은 VG의 PV를 기준으로 rescan과 multipath 크기 갱신을 수행하고 다시 검증합니다. 첫 적용에서는 참여 호스트 중 가장 많은 경로 수를 기준으로 누락을 판별하며, 이후에는 저장된 경로 수도 사용합니다.

## 운영 중인 GFS2에 적용

각 Cube에서 적용 전 98·99 규칙 파일의 존재 여부와 원본, 호스트·WWID·HCTL별 현재 모드를 기록합니다. 롤백에 사용할 이전 RPM도 확보합니다. 모든 참여 Cube가 새 Cockpit RPM을 실행하는 상태에서 GFS2를 마운트한 Cube 한 대에서 관리자 권한으로 다음 명령을 실행합니다. 파일시스템의 실제 마운트 경로를 지정합니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/gfs/gfs_manage.py \
  --apply-writesame --mount-point /mnt/glue-gfs
```

명령은 마운트에서 VG를 찾아 PV의 WWID를 수집하고, 클러스터 설정에 등록된 모든 Cube에 적용합니다. 기존 GFS2에서 재포맷 없이 실행할 수 있습니다. 출력에는 호스트·WWID별 HCTL, 장치명, 경로 상태, 적용 전·후 모드, `provisioning_mode` 및 FC 경로의 `write_zeroes_max_bytes`가 포함됩니다. 재실행하면 동일한 정책을 검증합니다.

각 호스트에서 등록된 WWID의 현재 모드와 예상 경로 수를 읽기 전용으로 확인할 수 있습니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py check
```

## 재부팅과 경로 복구

`/etc/udev/rules.d/98-ablestack-gfs-zeroing.rules`에 WWID별 모드, multipath UUID, 최소 경로 수를 보관합니다. 기존 98 규칙의 등록 목록과 최소 경로 수는 이관 과정에서 이어받습니다. `/etc/udev/rules.d/99-ablestack-gfs-writesame.rules`에서는 적용 대상 WWID의 기존 zeroing 규칙을 제거합니다. 대상 외 줄은 보존하며, 적용 범위나 다른 동작을 함께 가진 규칙을 판별할 수 없으면 중단합니다.

udev는 일치하는 장치의 `add`·`change` 이벤트마다 대상 모드를 적용합니다. `writesame_16_unmap`은 이벤트에서도 FC와 장치 지원을 확인해야 적용됩니다. Pacemaker 시작 전과 일반 SCSI 재검색은 등록된 정책을 다시 읽습니다. RPM 설치 중에는 기존 정책을 읽을 수 있도록 유지하고, 모든 호스트 업그레이드 후 위 명령을 실행하면 새 정책으로 전환됩니다.

## 부분 실패 복원

적용 전에 각 Cube가 98·99 파일과 대상 경로별 모드를 `/var/lib/ablestack/gfs-writesame-transaction.json`에 저장합니다. 적용이나 검증이 실패하면 조정 Cube가 참여 호스트에 파일과 모드 복원을 요청하고, 호스트는 실제 값이 돌아왔는지 읽어 확인합니다. `복원 확인`이 출력되면 오류 원인을 해소한 뒤 다시 적용할 수 있습니다.

오류에 `복원 미완료`가 표시되면 연결과 원래 WWID의 경로를 복구한 뒤 실패한 Cube에서 `TRANSACTION_ID`에 출력된 작업 ID를 지정해 복원을 재시도합니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py rollback "$TRANSACTION_ID"
```

`전 호스트 적용·검증 완료`와 함께 `정리 미완료`가 출력되면 같은 Cube에서 `verify`에 작업 ID를 지정해 확인하고 `finalize`에 작업 ID를 지정해 복원 기록을 정리합니다. 미완료 기록이 있는 동안 해당 Cube의 새 정책 적용과 Pacemaker 시작 전 처리는 보류됩니다.

이전 RPM으로 롤백하는 경우 유지보수 상태에서 적용 전 98·99 규칙 원본과 파일 권한을 먼저 복원하고, 당시 없던 파일은 제거한 뒤 udev 규칙을 다시 읽힙니다. 아래 정책 해제 절차와 같이 WWID를 대조해 커널 모드도 복원합니다. 이전 RPM으로 되돌린 뒤 해당 버전의 `check`와 Pacemaker 상태를 확인합니다.

## 정책 해제

LUN을 GFS2에서 제거해 다른 용도로 돌리거나 운영자가 정책을 원복하기로 한 경우, 적용 당시의 JSON 출력에서 해당 WWID와 경로별 원래 값을 확인합니다. 각 Cube에서 `SCSI_WWID`에 실제 WWID를 지정해 제품의 영구 정책에서 제거합니다. 이전에 별도로 설치한 운영자 udev 규칙과 부팅 서비스가 같은 WWID에 적용되는 경우 함께 정리합니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py forget "$SCSI_WWID"
```

`forget`은 현재 커널의 모드를 바꾸지 않습니다. 원래 모드 복원이 필요한 경우 GFS2 I/O를 중지하고, 현재 각 SCSI 경로의 WWID가 일치하는지 확인한 다음 기록된 경로별 값을 복원합니다. 동일 WWID를 다시 관리 대상으로 추가하거나 증설하면 제품 정책이 다시 적용됩니다.

## 1번 클러스터 검증 절차

1번 클러스터에서 실제 호스트 수, GFS2 마운트 경로, FC 경로 수를 먼저 확인합니다. 아래의 `/mnt/glue-gfs`와 리소스 이름은 예시입니다. 기존 GFS2에 정책을 적용하는 단계는 디스크 메타데이터를 변경하지 않습니다. 다중 LUN 증설 단계는 신규 LUN 두 개의 파티션 테이블을 만들고 대상 VG에 영구 편입하므로, 증설이 승인된 GFS2와 비어 있는 시험용 LUN 두 개를 사용합니다.

### 1. 작업 전 기준값 기록

같은 빌드의 `ablecube`와 `ablecube-agent`가 모든 참여 Cube에 설치되어 있는지 `rpm -q ablecube ablecube-agent`로 확인합니다. `sudo pcs status --full`에서 모든 참여 호스트와 대상 GFS2 리소스 상태를 확인합니다. 모든 호스트에서 `sudo multipath -ll`을 저장하고 SAN 매핑과 대조해 기존 LUN 및 신규 LUN의 호스트별 예상 FC 경로 수를 기록합니다. 비교군으로 대상 VG에 속하지 않는 FC LUN WWID 하나도 정합니다. Multipath 별칭은 호스트별로 다를 수 있으므로 WWID로 대조합니다. [RHEL DM Multipath 운영 문서](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/configuring_device_mapper_multipath/managing-multipathed-volumes_configuring-device-mapper-multipath)

대상 GFS2가 마운트된 Cube 한 대에서 아래 값을 확인합니다. 이후 명령은 같은 Bash 세션에서 단계별로 실행합니다. `pcs resource config`의 `directory`, `device`, `fstype`을 실제 마운트와 대조합니다.

```bash
PLUGIN=/usr/share/cockpit/ablestack
MOUNT=/mnt/glue-gfs
GFS_NAME=glue-gfs
LOG=$(mktemp -d /tmp/gfs-cluster1.XXXXXX)
set -o pipefail

findmnt --mountpoint "$MOUNT" --output TARGET,SOURCE,FSTYPE
SOURCE_LV=$(findmnt --noheadings --output SOURCE --mountpoint "$MOUNT")
sudo lvs --noheadings --options vg_name,lv_name -- "$SOURCE_LV"
sudo pcs resource config "$GFS_NAME"

# 위 lvs 출력과 대조해 실제 VG/LV 이름을 지정합니다.
VG=vg_glue
LV=lv_glue

snapshot_gfs() {
    date -Is
    hostname
    sudo pcs status --full
    findmnt --mountpoint "$MOUNT" --output TARGET,SOURCE,FSTYPE
    sudo blkid -s TYPE -s UUID -- "$SOURCE_LV"
    sudo pvs --select "vg_name=$VG" --units b --nosuffix -o pv_name,pv_uuid,vg_name,pv_size
    sudo lvs --units b --nosuffix -o vg_name,lv_name,lv_uuid,lv_size -- "$VG/$LV"
    df -B1 --output=size,used,avail,target -- "$MOUNT"
}

snapshot_gfs | tee "$LOG/01-before.txt"
```

각 Cube에서 아래 조회를 실행해 기존·신규·비교군 WWID의 경로와 현재 모드를 남깁니다. 샘플 WWID는 실제 SCSI WWID로 교체합니다. 같은 목록으로 작업 후에도 조회할 수 있습니다.

```bash
sudo bash -s -- naa.REPLACE_EXISTING naa.REPLACE_NEW1 naa.REPLACE_NEW2 naa.REPLACE_CONTROL <<'BASH'
hostname
for wwid in "$@"; do
    count=0
    for path in /sys/class/scsi_disk/*; do
        value=$(cat "$path/device/wwid" 2>/dev/null) || continue
        [[ "$value" == "$wwid" ]] || continue
        count=$((count + 1))
        printf '%s %s zeroing=%s provisioning=%s\n' "$wwid" "${path##*/}" \
            "$(cat "$path/zeroing_mode" 2>/dev/null || printf unavailable)" \
            "$(cat "$path/provisioning_mode" 2>/dev/null || printf unavailable)"
    done
    printf '%s paths=%s\n' "$wwid" "$count"
done
BASH
```

### 2. 기존 GFS2에 정책 적용

조정 Cube 한 대에서 다음을 실행합니다. 출력의 `val.hosts`에 참여 호스트가 모두 있는지, 각 호스트에 기존 PV의 WWID와 예상 경로가 모두 있는지 확인합니다. 같은 명령을 재실행해 경로 수와 등록 WWID가 같고 각 `previous_modes` 값이 목표 `mode`와 일치하는지 확인합니다.

```bash
sudo python3 "$PLUGIN/python/gfs/gfs_manage.py" --apply-writesame --mount-point "$MOUNT" \
    | tee "$LOG/02-apply.json"
sudo python3 "$PLUGIN/python/gfs/gfs_manage.py" --apply-writesame --mount-point "$MOUNT" \
    | tee "$LOG/02-apply-again.json"
snapshot_gfs | tee "$LOG/02-after.txt"
```

각 Cube에서 `sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py check`와 1단계 WWID별 조회를 실행합니다. 지원되는 FC의 대상 경로가 모두 `writesame_16_unmap`이고, 비교군의 모드와 기존 LUN의 `provisioning_mode`가 기준값과 같아야 합니다. GFS2 UUID, 기존 PV UUID, LV UUID·크기, 파일시스템 크기와 마운트 상태를 적용 전과 비교합니다. 이 단계에서 아래 **데이터 확인**의 할당 및 읽기·쓰기 시험을 한 번 실행합니다. [이슈 #523](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/523)

### 3. 신규 FC LUN 두 개를 한 번에 증설

두 LUN을 모든 참여 Cube에 매핑한 뒤 조정 Cube에서 아래 검색을 실행합니다. `code=200`을 확인하고 모든 Cube에서 `multipath -ll`과 WWID별 조회를 다시 확인합니다. 신규 LUN의 **multipath 전체 장치**를 골라 `lsblk`에서 하위 파티션을 확인하고 `wipefs --no-act`와 `pvs`로 기존 서명과 VG 멤버십이 없는지 확인합니다. 신규 WWID가 이 시점의 등록 정책에 이미 포함되어 있으면 신규 등록 시험에는 다른 빈 LUN을 선택합니다.

```bash
sudo python3 "$PLUGIN/python/clvm/disk_manage.py" --scan | tee "$LOG/03-scan.json"
```

Cockpit에서 **GFS 디스크 확장 → 새로운 LUN 디스크 추가**를 선택합니다. 대상 GFS2 하나와 확인된 신규 LUN 두 개를 선택하고 한 번 실행합니다. CLI로 검증할 경우 UI 대신 아래 명령을 한 번 실행합니다. 디스크 변수에는 실제 `/dev/disk/by-id/dm-uuid-mpath-…` 경로를 넣습니다. CLI의 `--non-stop-check false`는 이번 시험에서 PCS maintenance-mode 설정을 건드리지 않는 값입니다.

```bash
LUN_A=/dev/disk/by-id/dm-uuid-mpath-REPLACE_A
LUN_B=/dev/disk/by-id/dm-uuid-mpath-REPLACE_B

sudo python3 "$PLUGIN/python/clvm/disk_manage.py" --add-extend \
    --vg-names "$VG" --lv-names "$LV" --mount-point "$MOUNT" --gfs-name "$GFS_NAME" \
    --disks "$LUN_A,$LUN_B" --non-stop-check false | tee "$LOG/03-add-extend.json"

snapshot_gfs | tee "$LOG/03-after.txt"
```

CLI 결과는 셸 종료 코드와 함께 JSON의 `code`를 확인합니다. 합격 기준은 두 신규 WWID가 대상 VG에 각각 한 번씩 추가되고 기존 PV UUID가 보존되며, 같은 LV와 GFS2 UUID로 용량이 증가하는 것입니다. 각 Cube에서 제품의 `check`와 경로 조회를 반복해 기존·신규 FC WWID 전 경로가 `writesame_16_unmap`인지 확인합니다. 예를 들어 참여 Cube 3대, 기존 LUN 1개와 신규 LUN 2개, Cube당 LUN별 경로 4개라면 총 36경로가 합격 기준입니다. 1번 클러스터의 실제 기준은 1단계에서 기록한 경로 수를 사용합니다. [이슈 #538](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/538)

### 4. 증설한 GFS2 재검색

조정 Cube에서 대상 GFS2를 지정해 재검색합니다. 이 명령은 VG에 현재 편입된 모든 LUN을 대상으로 하며, LUN 추가와 파일시스템 확장은 3단계에서 완료됩니다.

```bash
sudo python3 "$PLUGIN/python/clvm/disk_manage.py" --rescan \
    --vg-names "$VG" --lv-names "$LV" --mount-point "$MOUNT" | tee "$LOG/04-rescan.json"

snapshot_gfs | tee "$LOG/04-after.txt"
```

`code=200`과 참여 Cube별 기존·신규 WWID 보고서를 확인합니다. 각 Cube에서 `check`, `multipath -ll`, WWID별 조회를 반복합니다. 경로 수는 SAN 기준과 같고 각 FC 경로는 `writesame_16_unmap`이어야 합니다. `provisioning_mode`와 비교군 설정은 작업 전 값과, VG 멤버십·GFS2 UUID·LV 및 파일시스템 크기는 증설 직후 값과 비교합니다. 아래의 데이터 확인도 다시 실행합니다.

### 5. 경로 누락 시 증설 중단 확인

이 시험은 별도의 시험용 GFS2와 미편입 FC LUN에서 수행합니다. 시험 LUN만 한 Cube에서 일부 경로가 보이지 않도록 SAN 매핑을 준비하고, 조정 Cube에서는 전체 경로가 보이는 상태로 3단계 증설을 요청합니다. 기존 VG에 속한 경로에는 변경을 가하지 않습니다.

실패 응답에 호스트와 WWID, 실제·예상 경로 수 또는 multipath 경로 불일치가 표시되고, 대상 시험 LUN에 새 파티션과 PV가 생기기 전에 중단되면 합격입니다. `lsblk`, `pvs`, `lvs`, `df`의 전후 기록으로 확인합니다. 매핑을 복원한 뒤 일반 검색과 같은 증설 요청을 반복해 시험 LUN이 한 번만 편입되는지 확인합니다. 증설 실패 시점이 이 사전검증 이후라면 신규 LUN에 파티션 또는 PV가 이미 생성됐을 수 있으므로, 현재 상태를 먼저 확인합니다. [이슈 #538](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/538)

### 데이터 확인

GFS2가 마운트된 상태에서 시험 파일을 새로 생성해 64 KiB를 할당하고, 기록한 데이터를 다시 읽어 비교합니다. 조정 Cube와 다른 참여 Cube에서 각각 실행합니다. 종료 코드가 0이면 합격입니다.

```bash
sudo bash -se -- "$MOUNT" <<'BASH'
mount_dir=$1
[[ $(findmnt --noheadings --mountpoint "$mount_dir" --output FSTYPE) == gfs2 ]]
test_file=$(mktemp -- "$mount_dir/.writesame-test.XXXXXXXX")
expected=$(mktemp)
trap 'rm -f -- "$test_file" "$expected"' EXIT
fallocate --length 65536 -- "$test_file"
[[ $(stat -c %s -- "$test_file") == 65536 ]]
dd if=/dev/urandom of="$expected" bs=65536 count=1 status=none
dd if="$expected" of="$test_file" bs=65536 count=1 conv=notrunc,fsync status=none
cmp -- "$test_file" "$expected"
BASH
```

Cloud 통합 시험에서는 여유 용량을 확인한 뒤 [Mold #2316](https://github.com/ablecloud-team/ablestack-cloud/issues/2316)의 디스크 형식·할당 옵션을 확인합니다. 1 TiB RAW와 QCOW2 `falloc`의 생성 시간을 각각 기록하고 시험 VM에 연결합니다. 게스트 파일을 써서 읽어 본 뒤 VM 재기동과 다른 Cube에서의 재연결 후 파일 해시를 비교합니다. 원본과 참조 볼륨이 둘 다 Ready인지 확인하고, 서로 다른 Cube에서 각각 `virsh domblklist`로 열린 호스트 파일을 식별해 GFS2 UUID와 inode가 일치하는지 확인합니다. RAW 미기록 영역의 값은 별도로 관찰합니다. LUN의 `LBPRZ`는 SCSI 장치의 기능을 나타내며 GFS2에서 할당된 RAW 이미지의 미기록 영역 전체에 대한 보장을 제공하지 않습니다. [이슈 #539](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/539)

결과에는 Cockpit 빌드, 대상 GFS2 UUID, 호스트·WWID별 예상/실제 경로 수, 비교군 모드, 단계별 JSON과 용량 스냅샷, VM 파일과 참조 볼륨 검증 결과를 남깁니다. 재부팅이나 물리 FC 경로 복구를 수행했다면 그 결과를 재검색과 구분해 기록합니다.
