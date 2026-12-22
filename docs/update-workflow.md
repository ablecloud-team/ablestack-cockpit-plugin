# 패키지 업데이트 구분과 Mold HA 제어

Cockpit 업데이트 창에는 **전체 패키지 업데이트**, **Mold 패키지 업데이트**,
**기타 패키지 업데이트**, **ABLESTACK Tools 업데이트**가 있습니다.

| 구분 | ISO 및 실행 스크립트 | 처리 범위 |
| --- | --- | --- |
| 전체 | 통합 RPM ISO 또는 기존 OS 전체 ISO의 `update/update-all.sh` | JSON 역할별 전체 목록 또는 기존 OS 업데이트 |
| Mold | `update/update-mold.sh` | JSON 역할별 목록 중 Mold RPM (기존 Mold 전용 ISO도 지원) |
| 기타 | 통합 RPM ISO의 `update/update-all.sh --scope packages` | JSON 역할별 목록 중 Mold 이외의 RPM |
| Tools | `update/update-qemu-exec-tools.sh` | 전체 업데이트 및 재부팅 후 커널이 일치할 때 설치 |

전체·Mold·기타 업데이트를 실행할 때 UI에서 Mold API 주소, 관리자 ID와 비밀번호를
입력합니다. 비밀번호는 숨겨 입력하며 시작 요청 처리 후 지웁니다. 버전 확인과 로그
조회에는 인증정보를 보내지 않습니다. Tools 업데이트는 Mold 인증을 요구하지 않습니다.

현재 호스트의 Mold 클러스터와 그 안의 전체 Routing 호스트 HA를 비활성화하고
비동기 작업 완료 및 실제 HA 설정을 확인한 뒤 업데이트합니다. 스크립트가 성공하고
Mold에서 전체 호스트 Up/Enabled 및 동일한 클러스터 구성을 확인한 후 호스트 HA를
켜고 마지막으로 클러스터 HA를 켭니다. HA Available 상태까지 확인해야 완료입니다.
실패하면 자동 활성화를 중단하며, 부분 활성화 실패 시 다시 비활성화를 시도합니다.
API 장애 시에는 실제 HA 상태와 로그를 확인하고 원인 해결 후 재실행합니다.

인증정보는 표준 입력 및 익명 파이프로만 전달합니다. React 브리지의 업데이트 실행
요청은 `request.json`을 만드는 작업 큐에 넣지 않습니다. 명령행·환경변수·작업 요청
파일·로그에 ID/비밀번호/API 키를 기록하지 않습니다. API 키는 기존 쌍을 재사용하며,
키가 전혀 없을 때만 일반 실행에서 최초 발급합니다. 기존 키를 회전하지 않습니다.

HA 제어는 각 호스트 실행 단위입니다. 동일 클러스터의 여러 호스트에서 동시에
실행하지 않습니다. ISO/스크립트 직접 실행은 터미널에서 Mold ID/비밀번호를 묻고
백그라운드 작업을 시작합니다. 직접 사용할 ISO에는 `mold-ha.py`를 업데이트
스크립트 옆에 함께 넣습니다. Cockpit에는 `python/host/mold-ha.py`가 필요하며,
이 모듈이 없는 구버전 도우미로 HA 제어를 우회해 설치하지 않습니다.

통합 RPM ISO는 `update/manifest.json`의 `ablestack-rpm-update` v3 형식으로 판별합니다.
`rpms/repodata/repomd.xml`, `SHA256SUMS`, RPM 헤더 및 루트 `packages.json`을 검증합니다.
JSON에는 `host`, `scvm`, `ccvm` 배열을 모두 정의하며 RPM 헤더의 정확한 패키지 이름
(또는 `이름.아키텍처`)을 적습니다. React 화면에서 선택 범위의 역할별 목록을 표시합니다.
설치된 패키지는 업데이트하고 미설치 패키지는 설치합니다. 목록 밖의 RPM은 설치·업데이트
하지 않으며 새 의존성도 그 역할의 JSON에 명시해야 합니다. 누락된 의존성은 사전 검사에서
중단합니다. Mold RPM이 전혀 없는 ISO도 정상 처리하고, 선택 범위가 비면 생략합니다.
`host`에는 `mold-common`, `mold-agent`를, `ccvm`에는 `mold-common`, `mold-management`,
`mold-usage`, `mold-ui`를 지정할 수 있습니다. 구형 설치와 ISO의 `cloudstack-*` 이름도
같은 역할 규칙으로 처리합니다. `scvm`은 두 계열의 Mold 패키지를 제외합니다.
역할 목록에는 RPM 헤더의 이름을 쓰며 빌드 날짜와 릴리스는 헤더에서 따로 읽습니다.
`mold-*` RPM을 설치할 때는 ISO에 포함된 빌드·실행 스크립트도 새 이름을 지원해야 합니다.

VM 구성에서는 SCVM을 생략합니다. HCI에서 SCVM 목록이 비어 있으면 생략하고,
항목이 있으면 실행 중인 로컬 SCVM을 처리합니다. CCVM 목록이 비어 있거나
`cloudcenter_res`가 다른 호스트에서 실행 중이거나 로컬 CCVM이 정지 상태이면 CCVM을
생략합니다. 통합 RPM 실행기는 CCVM을 마이그레이션하지 않습니다.

통합 RPM ISO는 전체/Mold/기타 탭에서 같은 ISO를 쓰며 OS 설치용 `ks/`를 요구하지
않습니다. 이전 v2 RPM ISO와 전용 Mold/기타 ISO도 지원합니다. 기존 OS 전체 ISO만
`ks/ablestack-ks.cfg`를 요구하고 `--include-cockpit`을 전달합니다.
이 문서의 이후 OS·펌웨어·firewalld·Tools 절차는 기존 OS 전체 업데이트에 관한 설명입니다.

`tools/properties/`의 패키지 JSON은 RPM의 설치 전후 도구가 기존 값을 우선하여
재귀 병합하고 새 키만 추가합니다. OS 전체 `update-all.sh`도 HOST·SCVM·CCVM의
후처리에서 이전 디렉터리를 통째로 복원하지 않고 JSON 값을 병합합니다.
새 파일과 새 키를 남기며 기존 배열과 `false`·빈 값도 유지합니다.
자세한 동작과 오류 복구는 [RPM 설정 보존 안내](../tools/makerpm/README.md#설정-파일-처리)를 참고합니다.

# 전체 업데이트와 ABLESTACK Tools 업데이트

업데이트 ISO의 `update/` 디렉터리에 다음 파일을 함께 넣습니다.

- `mold-ha.py` (직접 실행 시 업데이트 스크립트와 함께 필요)
- `update-all.sh`
- `update-qemu-exec-tools.sh`
- `update-mold.sh` (Mold 업데이트를 제공하는 ISO)

## 전체 업데이트

```bash
bash /마운트경로/update/update-all.sh --include-cockpit
tail -f /var/log/ablestack-update.log
```

`update-all.sh`는 Mold 인증 후 Python의 새 세션에서 HA 제어와 업데이트를 진행하고 PID를 출력한 뒤 반환합니다.
표준 입력은 분리하고 출력은 기존 로그에 기록합니다. SSH 연결이 끊겨도 작업이 계속됩니다.
네트워크 단절 자체를 방지하는 기능은 아닙니다.
ISO에서 직접 실행한 경우 작업이 완료될 때까지 마운트를 유지합니다.

Cockpit의 **전체 업데이트**도 같은 스크립트를 실행합니다. 시작 응답은 업데이트 완료를 의미하지 않습니다.
영어 원본 로그의 `Full update finished: completed.`를 확인한 후 사용자가 직접 재부팅합니다.
실패 시에는 `Full update finished: failed (exit=...)`와 종료 코드를 기록합니다.

전체 업데이트에서는 호스트·SCVM·CCVM 모두 `ablestack-qemu-exec-tools*` 패키지를 제외합니다.
Tools ISO의 `install-linux.sh`도 실행하지 않습니다.
기존 `--nobest`, 종속성 보류 기록, 커널 부팅 준비 처리는 유지합니다.

## 재부팅 후 Tools 업데이트

```bash
uname -r
bash /마운트경로/update/update-qemu-exec-tools.sh --check
bash /마운트경로/update/update-qemu-exec-tools.sh
```

실행 커널, 최신 설치된 `kernel-core`, ISO의 현재 아키텍처용 최신 `kernel-core`를 비교합니다.
세 버전이 일치하고 커널 모듈·부팅 이미지가 있어야 설치합니다.
불일치하면 현재 커널과 대상 커널을 화면 및 `/var/log/ablestack-update.log`에 기록하고 중단합니다.
설치 프로그램 실패는 오류로 처리하며, 설치 후 Tools 패키지 존재도 확인합니다.

Cockpit에서 **ABLESTACK Tools 업데이트**를 선택하면 버전 확인 단계에서 커널을 검사하고,
실행 시 `update/update-qemu-exec-tools.sh`를 실행합니다.
전체 업데이트가 복사한 파일을 보존한 경우 마운트 경로에 `/opt/ABLESTACK_UPDATE`를 입력해
ISO를 다시 복사하지 않고 실행할 수 있습니다.

전체 업데이트와 Tools 설치는 같은 호스트 잠금을 사용합니다. Cockpit의 Mold 업데이트도 이 잠금을 사용합니다.
실행 중인 작업이 있으면 복사 대상 삭제나 새 업데이트 실행 전에 중단합니다.

## 로그 표시 언어

호스트·SCVM·CCVM의 스크립트 진행·오류 메시지와 수동 실행 출력은 영어로 기록합니다.
`LC_ALL=C`를 사용하여 시스템 명령의 출력 언어도 영어로 맞춥니다.
전체/Tools 원본 로그는 `/var/log/ablestack-update.log`, Mold 원본 로그는
`/var/log/ablestack-mold-update.log`이며 IPMI 콘솔에서 그대로 조회할 수 있습니다.

Cockpit 업데이트 창의 **업데이트 로그**는 최근 300줄(최대 64 KiB)을 5초마다 조회하고,
알려진 스크립트 메시지만 한국어로 표시합니다. 타임스탬프, 대상 VM, 종료 코드,
커널 버전, 패키지 이름, 경로와 DNF/RPM의 원문 진단 내용은 보존합니다.
Tools의 버전 확인 및 설치 실패 메시지도 한국어로 표시합니다.
표시를 위한 변환은 원본 로그 파일을 수정하지 않습니다.

진행 로그는 `ablestack_update.py log --update-type all|mold|packages|tools`로 조회합니다.
이 조회는 업데이트나 서비스 재시작을 실행하지 않으며 임의 파일 경로를 받지 않습니다.
이전 한국어 로그는 기존 내용대로 표시합니다.

## OS 패키지 업데이트 중 firewalld 처리

`update-all.sh`는 호스트·SCVM·CCVM 각각의 RPM 업데이트 구간에 같은 처리를 적용합니다.
실행 중인 firewalld의 런타임 zone, 정책, IP set 항목 및 direct 규칙을 백업하고,
`systemctl mask --runtime --now firewalld.service`로 데몬을 정지하고 자동 활성화를 막습니다.
정지 시 삭제될 수 있는 기존 커널 규칙은 백업 후 즉시 재적용하여 업데이트 중 유지합니다.
iptables/ip6tables/ebtables, IP set 및 firewalld의 nftables 테이블을 처리합니다.
전체 nftables ruleset을 비우는 명령은 사용하지 않습니다.

RPM 처리가 반환되면 전용 EXIT 트랩이 임시 마스킹을 해제하고 기존 상태를 복원합니다.
원래 실행 중이었던 경우에만 서비스를 시작하고, 런타임 설정과 실행 상태를 검증합니다.
원래 정지·마스킹 상태였거나 설치되어 있지 않은 경우에는 새로 활성화하지 않습니다.
부팅 시 활성화 설정도 보존하며 런타임 규칙을 영구 설정으로 저장하지 않습니다.
복원 실패는 업데이트 실패로 반환하므로 커널 후처리나 완료 보고로 넘어가지 않습니다.
백업 실패나 안전하게 보존할 수 없는 timeout IP set은 정지·업데이트 전에 오류로 처리합니다.

백업은 해당 실행의 `/var/log/ablestack-update-packages/` 아래
`host-firewalld.*`, `scvm-firewalld.*`, `ccvm-firewalld.*` 디렉터리에 보존합니다.
VM 백업은 해당 VM에 남습니다. 정상 종료·패키지 실패·처리 가능한 종료 시그널에서 복원을 시도합니다.
SIGKILL이나 전원 차단에서는 트랩 실행을 보장할 수 없으며, 임시 마스크는 다음 부팅 때 사라집니다.

스토리지 검사는 시작 시 최근 5분의 오류를 확인한 뒤 커널 저널의 시작 지점을 기록합니다.
이번 실행 이후의 새 I/O 오류·hung task 등은 계속 실패로 처리합니다.
더 오래된 기록은 `host-kernel-before.log`에 보존하고 새 오류는 `host-kernel-errors.log`에 기록합니다.
커널 저널을 읽을 수 없는 경우에도 검사를 통과시키지 않습니다.

서비스·포트·rich rule의 `--timeout` 남은 시간은 firewalld 런타임 조회 API에 포함되지 않습니다.
런타임 규칙의 내용은 복원하지만 이 만료 시간은 재현하지 못하므로 시간제한 규칙을 사용하는 운영 정책은
별도로 확인해야 합니다. timeout IP set은 이 제약을 사전에 식별할 수 있어 정지 전에 오류로 처리합니다.

## 호스트 UEFI 펌웨어 형식 보존

신규 설치의 kickstart는 OVMF `.fd` 파일을 QCOW2로 변환하고 펌웨어 JSON 정의도 QCOW2로 맞춥니다.
`edk2-ovmf` RPM 업데이트가 같은 경로에 RAW 파일과 RAW JSON 정의를 설치하면,
기존 VM의 QCOW2 지정과 달라져 다음 시작 때 호환되는 EFI 펌웨어를 찾지 못할 수 있습니다.

전체 업데이트는 VM 업데이트 전과 호스트 RPM 처리 후 실제 이미지 형식을 검사합니다.
RAW인 `/usr/share/edk2/ovmf/*.fd`만 QCOW2로 변환하며 이미 QCOW2인 파일과 심볼릭 링크는 보존합니다.
변환 결과의 형식·가상 크기·원본과의 내용 일치를 검사한 뒤 파일을 교체하고,
해당 파일을 참조하는 펌웨어 JSON의 형식 필드만 맞춥니다. 커널 RPM 업데이트가 실패해 반환된 경우에도
펌웨어 복구를 시도하며, 복구 성공을 전체 업데이트 성공으로 보고하지 않습니다.
백업과 원래 경로 목록은 해당 실행의 `host-uefi-*` 디렉터리에 남깁니다.

로컬에 영구 정의된 SCVM·CCVM은 비활성 XML의 펌웨어 형식을 실제 파일과 대조하고,
필요한 경우 XML을 백업한 뒤 형식 속성만 수정합니다. machine type, Secure Boot 정책과 VM 디스크는
변경하지 않습니다. 관리 주체가 별도의 XML로 생성하는 일시적 VM을 영구 VM으로 재정의하지 않습니다.
VM 시작과 재부팅은 자동으로 실행하지 않습니다.

커널 업데이트 시 VM NVRAM을 삭제하는 동작은 기본적으로 비활성화합니다.
이전 스크립트가 남긴 SCVM·CCVM 초기화 예약 파일도 백업으로 이동하며, 기존 NVRAM 내용은 보존합니다.
NVRAM이 없는 경우에는 실제 템플릿 형식으로 XML을 맞추고 다음 VM 시작 때 libvirt가 생성하도록 합니다.
기존 NVRAM의 가상 크기가 템플릿과 다르면 삭제하거나 변환하지 않고 오류로 중단합니다.

이미 EFI 형식 불일치로 SCVM 시작이 실패한 호스트는 수정된 스크립트의 복구 전용 옵션을 사용합니다.
이 옵션은 ISO 데이터, 실행 중인 SCVM 또는 패키지 업데이트를 요구하지 않으며,
전체 업데이트와 같은 호스트 잠금을 획득한 뒤 포그라운드로 실행합니다.

```bash
bash /마운트경로/update/update-all.sh --repair-vm-firmware
# 복구 완료를 확인한 뒤 실행
virsh start scvm
virsh domstate scvm
```

복구 로그도 `/var/log/ablestack-update.log`에 기록합니다. 복구 완료는 OS 전체 업데이트 완료를 의미하지 않습니다.
