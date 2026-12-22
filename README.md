# cockpit-plugin-ablestack
ABLESTACK manages and distributes necessary packages and virtual machine appliances using Cockpit. cockpit-plugin-ablestack is a plugin that adds ABLESTACK component distribution to Cockpit.

일반 sudo 계정으로 접속하려면 Cockpit의 관리자 접근을 활성화합니다. 호스트·관리 VM 간
통신을 사용하기 전에 [노드 에이전트 등록 및 배포 안내](tools/node-agent/README.md)를
따라 상호 TLS 연결을 준비합니다. RPM 빌드와 업데이트 시 설정 보존 동작은
[RPM 빌드 안내](tools/makerpm/README.md)를 참고합니다.
공통 Kickstart 설치 후 브리지와 클러스터 구성 준비 단계에서 통신을 등록하는 절차는
[클러스터 준비 안내](tools/node-agent/README.md#공통-kickstart와-클러스터-구성-준비)를 참고합니다.

`ablestack-europa-react` 브랜치의 **ABLESTACK** 메뉴는 React 화면을 엽니다.
호스트 대시보드·라이선스·배포·구성·운영 작업과 SCVM의 스토리지 서비스 관리를
현재 Python·Shell·Cube Agent에 연결합니다. [React 빌드·시험 적용 안내](frontend/README.md)를 참고합니다.

클러스터 종류 선택 화면의 PowerFlex와 ABLESTACK-HCI-Filesystem은 기본적으로 숨깁니다.
표시하려면 `/usr/share/cockpit/ablestack/tools/properties/ablestack.json`의 기존 `ui` 항목에
아래 값을 추가하거나 변경한 뒤 마법사를 다시 여세요. 두 항목은 각각 제어할 수 있습니다.

```json
"ui": {
    "scvm_lun_passthrough": false,
    "cluster_type_powerflex": true,
    "cluster_type_hci_filesystem": true
}
```

두 설정은 기본값이 `false`이며, 항목이 없는 기존 설정 파일에서도 숨김으로 처리합니다.
`true`는 문자열이 아닌 JSON 불리언 값으로 지정합니다. 구성 준비 마법사의 카드·설명과
배포 작업 제어의 제품 선택에 적용하며, 이미 등록된 프로파일의 제품 종류는 유지합니다.

SCVM 배포 마법사는 기본적으로 PCI·Disk Passthrough만 표시합니다. LUN Passthrough도
표시하려면 해당 Cube 호스트의 `/usr/share/cockpit/ablestack/tools/properties/ablestack.json`에서
기존 설정을 유지한 채 아래 `ui` 항목을 추가하거나 값을 변경하고 마법사를 다시 여세요.

```json
"ui": {
    "scvm_lun_passthrough": true
}
```

`false` 또는 설정 누락 시에는 LUN 선택과 안내 문구를 숨깁니다. 이 값은 마법사의
표시만 제어하며 LUN XML 생성 및 배포 기능은 유지합니다. 설정에는 RPM의
`%config(noreplace)`를 적용하므로 업데이트 시 기존 값을 보존합니다.

ABLESTACK-VM의 GFS 스토리지 구성 마법사는 기본적으로 다중 경로(Multipath)를 사용합니다.
이전 단일 경로 구성이 필요한 경우 `ablestack.json`의 `ui.vm_storage_single_path`를
JSON 불리언 `true`로 설정한 뒤 마법사를 다시 열면 단일 경로를 선택할 수 있습니다.
기본값은 `false`이며, 항목이 없는 기존 설정 파일도 기본값을 사용합니다.

Disk Passthrough는 선택한 각 디스크의 실제 장치 경로와 커널의 `queue/rotational` 값을
확인합니다. 비회전 디스크(SSD·NVMe)로 확인되는 경우에만 VM XML에 `rotation_rate='1'`을
추가하며 HDD 또는 종류를 확인할 수 없는 디스크에는 해당 속성을 생략합니다.
