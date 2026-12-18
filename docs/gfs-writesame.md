# GFS2 공유 LUN의 writesame 정책

Cockpit은 관리 대상 GFS2에서 사용하는 SCSI LUN을 WWID로 식별합니다. 각 Cube의 해당 LUN 경로를 확인하고 `zeroing_mode=writesame`을 적용한 뒤 실제 값을 다시 읽습니다. 별도의 `provisioning_mode`와 스토리지의 Thin/Thick 설정은 유지됩니다.

신규 구성과 LUN 증설은 전 호스트에서 정책 검증이 끝난 뒤 파티션과 LVM을 변경합니다. 증설은 기존 VG의 PV와 신규 LUN을 함께 확인합니다. 일반 SCSI 재검색은 이미 등록된 LUN에 정책을 다시 적용합니다. 선택한 GFS2 재검색은 VG의 PV를 기준으로 rescan과 multipath 크기 갱신을 수행하고 다시 검증합니다. 첫 적용에서는 참여 호스트 중 가장 많은 경로 수를 기준으로 누락을 판별하며, 이후에는 저장된 경로 수도 사용합니다.

## 운영 중인 GFS2에 적용

모든 참여 Cube에 새 Cockpit RPM을 설치합니다. GFS2를 마운트한 Cube 한 대에서 관리자 권한으로 다음 명령을 실행합니다. 파일시스템의 실제 마운트 경로를 지정합니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/gfs/gfs_manage.py \
  --apply-writesame --mount-point /mnt/glue-gfs
```

명령은 마운트에서 VG를 찾아 PV의 WWID를 수집하고, 클러스터 설정에 등록된 모든 Cube에 적용합니다. 출력에는 호스트·WWID별 경로와 적용 직전 모드가 포함됩니다. 기존 정책과 디스크 데이터는 유지하면서 명령을 다시 실행할 수 있습니다. 호스트 오류가 발생하면 원인을 해소한 뒤 같은 명령을 다시 실행합니다.

각 호스트에서 등록된 WWID의 현재 모드와 예상 경로 수를 읽기 전용으로 확인할 수 있습니다.

```sh
sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py check
```

## 재부팅과 경로 복구

`/etc/udev/rules.d/98-ablestack-gfs-zeroing.rules`에 WWID 정책을 보관합니다. udev는 해당 WWID의 SCSI 경로가 추가되거나 재검증될 때 설정을 적용합니다. Pacemaker 시작 직전에는 현재 발견된 모든 등록 경로의 모드를 확인합니다. 아직 돌아오지 않은 경로에는 장치 이벤트에서 같은 정책이 적용됩니다. RPM 업데이트는 정책 파일을 보존합니다.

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

조정 Cube 한 대에서 다음을 실행합니다. 출력의 `val.hosts`에 참여 호스트가 모두 있는지, 각 호스트에 기존 PV의 WWID와 예상 경로가 모두 있는지 확인합니다. 같은 명령을 재실행해 경로 수와 등록 WWID가 그대로이고 `previous_modes`가 `writesame`인지 확인합니다.

```bash
sudo python3 "$PLUGIN/python/gfs/gfs_manage.py" --apply-writesame --mount-point "$MOUNT" \
    | tee "$LOG/02-apply.json"
sudo python3 "$PLUGIN/python/gfs/gfs_manage.py" --apply-writesame --mount-point "$MOUNT" \
    | tee "$LOG/02-apply-again.json"
snapshot_gfs | tee "$LOG/02-after.txt"
```

각 Cube에서 `sudo python3 /usr/share/cockpit/ablestack/python/common/gfs_writesame.py check`와 1단계 WWID별 조회를 실행합니다. 기존 대상 경로가 모두 `writesame`이고, 비교군의 모드와 기존 LUN의 `provisioning_mode`가 기준값과 같아야 합니다. GFS2 UUID, 기존 PV UUID, LV UUID·크기, 파일시스템 크기와 마운트 상태를 적용 전과 비교합니다. 사용량은 운영 I/O로 달라질 수 있습니다. 이 단계에서 아래 **데이터 확인**의 작은 할당 시험을 한 번 실행합니다. [이슈 #523](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/523)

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

CLI 결과는 셸 종료 코드와 함께 JSON의 `code`를 확인합니다. 합격 기준은 두 신규 WWID가 대상 VG에 각각 한 번씩 추가되고 기존 PV UUID가 보존되며, 같은 LV와 GFS2 UUID로 용량이 증가하는 것입니다. 증가분은 LVM 익스텐트와 파일시스템 메타데이터만큼 달라질 수 있습니다. 각 Cube에서 제품의 `check`와 경로 조회를 반복해 기존·신규 WWID 전 경로가 `writesame`인지 확인합니다. 예를 들어 참여 Cube 3대, 기존 LUN 1개와 신규 LUN 2개, Cube당 LUN별 경로 4개라면 총 36경로가 합격 기준입니다. 1번 클러스터의 실제 기준은 1단계에서 기록한 경로 수를 사용합니다. [이슈 #538](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/538)

### 4. 증설한 GFS2 재검색

조정 Cube에서 대상 GFS2를 지정해 재검색합니다. 이 명령은 VG에 현재 편입된 모든 LUN을 대상으로 하며, LUN 추가와 파일시스템 확장은 3단계에서 완료됩니다.

```bash
sudo python3 "$PLUGIN/python/clvm/disk_manage.py" --rescan \
    --vg-names "$VG" --lv-names "$LV" --mount-point "$MOUNT" | tee "$LOG/04-rescan.json"

snapshot_gfs | tee "$LOG/04-after.txt"
```

`code=200`과 참여 Cube별 기존·신규 WWID 보고서를 확인합니다. 각 Cube에서 `check`, `multipath -ll`, WWID별 조회를 반복합니다. 경로 수는 SAN 기준과 같고 각 경로는 `writesame`이어야 합니다. `provisioning_mode`와 비교군 설정은 작업 전 값과, VG 멤버십·GFS2 UUID·LV 및 파일시스템 크기는 증설 직후 값과 비교합니다. 아래의 데이터 확인도 다시 실행합니다.

### 5. 경로 누락 시 증설 중단 확인

이 시험은 별도의 시험용 GFS2와 미편입 FC LUN에서 수행합니다. 시험 LUN만 한 Cube에서 일부 경로가 보이지 않도록 SAN 매핑을 준비하고, 조정 Cube에서는 전체 경로가 보이는 상태로 3단계 증설을 요청합니다. 기존 VG에 속한 경로에는 변경을 가하지 않습니다.

실패 응답에 호스트와 WWID, 실제·예상 경로 수 또는 multipath 경로 불일치가 표시되고, 대상 시험 LUN에 새 파티션과 PV가 생기기 전에 중단되면 합격입니다. `lsblk`, `pvs`, `lvs`, `df`의 전후 기록으로 확인합니다. 매핑을 복원한 뒤 일반 검색과 같은 증설 요청을 반복해 시험 LUN이 한 번만 편입되는지 확인합니다. 증설 실패 시점이 이 사전검증 이후라면 신규 LUN에 파티션 또는 PV가 이미 생성됐을 수 있으므로, 현재 상태를 먼저 확인합니다. [이슈 #538](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/538)

### 데이터 확인

GFS2가 마운트된 상태에서 시험 파일을 새로 생성해 64 KiB 신규 할당의 전체 범위를 비교합니다. 조정 Cube와 다른 참여 Cube에서 각각 실행합니다. 종료 코드가 0이면 합격입니다.

```bash
sudo bash -se -- "$MOUNT" <<'BASH'
mount_dir=$1
[[ $(findmnt --noheadings --mountpoint "$mount_dir" --output FSTYPE) == gfs2 ]]
test_file=$(mktemp -- "$mount_dir/.writesame-zero.XXXXXXXX")
trap 'rm -f -- "$test_file"' EXIT
fallocate --length 65536 -- "$test_file"
[[ $(stat -c %s -- "$test_file") == 65536 ]]
cmp -n 65536 -- "$test_file" /dev/zero
BASH
```

Cloud까지 포함한 회귀 검증에서는 여유 용량을 확인하고, 증설한 GFS2에 새 **64 GiB 공유 RAW/falloc, cache none** 테스트 볼륨을 생성합니다. 게스트에서 초기화하거나 마운트하기 전에 시험 볼륨의 장치 경로를 `TEST_RAW`에 지정하고 `sudo blockdev --getsize64 "$TEST_RAW"`로 크기가 68,719,476,736바이트인지 확인합니다. `sudo cmp -n 68719476736 -- "$TEST_RAW" /dev/zero`의 종료 코드가 0이면 전체 제로 검증을 통과한 것입니다. 원본과 참조 볼륨이 둘 다 Ready인지 확인하고, 서로 다른 Cube에서 각각 `sudo virsh domblklist "$TEST_VM" --details`로 두 시험 VM이 실제로 연 호스트 파일을 식별합니다. 각 파일의 경로를 `SOURCE_FILE`에 지정해 `findmnt -n -T "$SOURCE_FILE" -o FSTYPE,UUID`와 `stat -Lc %i -- "$SOURCE_FILE"`를 실행합니다. 두 호스트에서 GFS2 UUID와 inode가 모두 일치하면 합격입니다. [이슈 #523 검증 기록](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/523) · [이슈 #538 완료 기준](https://github.com/ablecloud-team/ablestack-cockpit-plugin/issues/538)

결과에는 Cockpit 빌드, 대상 GFS2 UUID, 호스트·WWID별 예상/실제 경로 수, 비교군 모드, 단계별 JSON과 용량 스냅샷, 전체 제로 및 참조 볼륨 검증 결과를 남깁니다. 재부팅이나 물리 FC 경로 복구를 수행했다면 그 결과를 재검색과 구분해 기록합니다.
