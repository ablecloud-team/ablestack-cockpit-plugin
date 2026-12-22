# ABLESTACK 업데이트 재설계 인계

새 프로젝트의 업데이트 경로는 **Diplo 기반 장비 업데이트**와 **Europa 신규 설치 장비 업데이트** 두 가지로 둡니다. Diplo 기반 경로는 **Diplo → Europa 전환과 전환 후 Europa 후속 업데이트**를 포함합니다. 처음부터 Europa로 설치한 장비에는 **표준 Europa → Europa 업데이트**를 적용합니다. 전체·Mold·기타·Tools는 각 경로에서 선택할 수 있는 패키지 범위입니다.

Diplo 기반 장비는 표시 버전이 Europa로 바뀐 뒤에도 기존 Cockpit과 관리 구성을 유지합니다. 기존 Diplo 유지보수부터 최초 전환, 전환 후 업데이트까지 호스트·SCVM·CCVM의 `ablecube`, `ablecube-agent` 및 역할별 제외 대상 RPM에 같은 보호 정책을 적용합니다.

## 1. 현재 소스 위치

확인한 소스는 `/Users/ktcheon/DEV`의 로컬 작업본입니다. Cockpit 패키지 설치 경로는 `/usr/share/cockpit/ablestack`입니다.

| 위치 | 주요 파일 | 역할 |
| --- | --- | --- |
| `cockpit-plugin-ablestack-diplo` · `ablestack-diplo` · `868ee68` | `src/features/main.js` | 기존 Cockpit 업데이트 UI. `cockpit.spawn`으로 Python 도우미의 `info`, `run`, `log` 실행 |
| `cockpit-plugin-ablestack-europa` · `ablestack-europa` · `c46c9ed` | `frontend/src/status/ablestack-update-modal.tsx`, `frontend/src/services/api/version-update.ts`, `python/react_bridge/operations.py` | React UI가 `/api/v1/cube/version/update`를 호출하고 브리지가 Python 도우미 실행 |
| Diplo·Europa Cockpit 작업본 | `python/host/ablestack_update.py`, `python/host/mold-ha.py`, `python/host/package-policy.py` | ISO 검사, 실행 범위 결정, 작업 디렉터리와 잠금 처리, Mold HA 제어, 역할별 목록 해석 |
| Diplo·Europa Cockpit 작업본 | `docs/update-workflow.md` | 현행 UI 범위, HA, 로그, Tools, OS 업데이트 운영 문서 |
| `/Users/ktcheon/DEV/update-all.sh` | 기존 OS 전체 ISO용 `update/update-all.sh` 작업본 | ISO의 BaseOS·AppStream 저장소로 호스트와 해당 관리 VM을 패치. 방화벽·커널·재부팅 후처리 포함 |
| `/Users/ktcheon/DEV/ablestack-update-iso` | `build-iso.sh`, `manifest.json`, `packages.json`, `package-policy.py` | 통합 RPM ISO v3 빌드. RPM 헤더와 역할 선언 검사, `repodata`와 `SHA256SUMS` 생성 |
| `/Users/ktcheon/DEV/ablestack-update-iso` | `update-all.sh`, `update-mold.sh`, `mold-ha.py`, `README.md` | 통합 RPM ISO의 패키지 적용과 Mold HA·유지보수 제어. 기존 OS 전체 ISO의 동명 스크립트와 구현이 다름 |
| Europa Cockpit 작업본 | `tools/makerpm/ablestack.spec`, `tools/makerpm/rpmbuild.sh`, `tools/makerpm/properties_config.py` | `ablecube`, `ablecube-agent` 빌드와 RPM 설치 시 기존 설정 병합 |
| Europa Cockpit 작업본 | `tools/cloudinit/gencloudinit.py`, `tools/node-agent/bootstrap-vm.sh`, `tools/node-agent/cluster_enrollment.py`, `tools/node-agent/cube-agent.service` | Europa 신규 배포 VM의 agent 설치·등록과 서비스 구성 참고 |

## 2. 현재 실행 흐름

1. Cockpit이 ISO 마운트 경로를 받아 `ablestack_update.py info`를 실행합니다. OS 전체 ISO는 `ks/ablestack-ks.cfg`의 `ABLESTACK_VERSION`과 실행 스크립트를 확인합니다. 통합 RPM ISO v3는 매니페스트 형식, `packages.json`, 저장소 메타데이터, 체크섬 파일 및 RPM 헤더를 확인합니다. 이전 v2 및 전용 ISO 호환 경로도 코드에 남아 있습니다.
2. `run`은 잠금을 잡고 ISO를 다시 검사합니다. Cockpit은 일반적으로 `/opt/ABLESTACK_UPDATE`에 파일을 준비하고, 해당 유형의 작업을 시작합니다. `mold-ha.py`는 필요한 경우 Mold 인증, 대상 확인과 HA 제어를 담당합니다. Europa의 실행 경로에는 HA와 호스트 유지보수 옵션이 있으며 Standalone에서는 이 두 Mold 제어를 생략합니다.
3. 각 ISO의 실행기가 대상 머신과 RPM을 결정합니다. 현재 패키지 범위와 진입점은 다음과 같습니다.

   | 범위 | 실행기 | 대상 |
   | --- | --- | --- |
   | 전체 | `update/update-all.sh` | 기존 OS 전체 ISO의 OS 업데이트 또는 통합 RPM ISO의 역할별 전체 목록 |
   | Mold | 기존 `update/update-mold.sh` 또는 통합 RPM ISO의 `--scope mold` | 역할별 `cloudstack*` 목록 |
   | 기타 | 통합 RPM ISO의 `--scope packages` | 역할별 목록 중 `cloudstack*` 이외의 RPM |
   | Tools | `update/update-qemu-exec-tools.sh` | 실행 중인 커널, 설치된 최신 커널, ISO의 대상 커널이 일치할 때 별도 실행 |

4. 통합 RPM 실행기는 `host`, `scvm`, `ccvm` 목록을 실제 설치 대상과 DNF 의존성 후보에 적용합니다. 게스트는 SSH로 사전 검사합니다. 로컬에서 실행 중이고 대상인 CCVM·SCVM을 처리한 뒤 호스트를 패치합니다. VM 구성은 SCVM을 생략합니다. CCVM이 다른 호스트에서 실행 중이면 이번 실행에서 생략하고, 해당 호스트에서 별도 실행해야 합니다. Standalone의 역할 목록에 CCVM 패키지가 있으면 로컬 CCVM 실행이 필요합니다. 사전 검사나 게스트 처리가 실패하면 호스트 패치 전에 중단합니다.
5. UI의 시작 응답은 작업이 시작됐다는 뜻입니다. `ablestack_update.py log`로 진행을 조회합니다. 현재 로그 경로는 범위와 ISO 실행기에 따라 `/var/log/ablestack-update.log`, `/var/log/ablestack-mold-update.log`, `/var/log/ablestack-rpm-update.log`를 사용합니다. 완료 여부는 실행기 종료 결과와 후속 검증으로 판단합니다.

## 3. Diplo에서 Europa RPM이 설치될 수 있는 이유

- **두 빌드의 주 RPM 이름은 `ablecube`로 같습니다.** Diplo 명세에는 `ablecube-agent` 의존성이 없습니다. Europa 명세의 `Requires: ablecube-agent = %{version}-%{release}`는 주 RPM과 정확히 일치하는 버전·릴리스의 agent를 요구합니다. Europa용 주 RPM이 업데이트 대상으로 선택되고 의존성도 해결되면 기존 UI를 React UI로 교체하고 agent를 함께 설치할 수 있습니다. agent 최초 설치 스크립트는 `cube-agent.service`와 설정 유닛을 활성화하고 설정 유닛의 시작을 요청합니다.
- **기존 OS 전체 ISO**에서 확인한 Diplo `ablestack_update.py`는 `all` 실행 시 `--include-cockpit`을 전달합니다. 이 옵션을 빼면 실행기의 Cockpit 관련 제외 패턴은 `*cockpit*`입니다. `ablecube`와 `ablecube-agent`는 이 패턴에 해당하지 않으므로 Diplo 기반 정책을 각 역할의 실제 RPM 트랜잭션에 명시해야 합니다.
- **통합 RPM ISO v3**에서는 `packages.json`의 역할별 목록이 대상과 의존성 후보를 제한합니다. Diplo 기반 경로에서는 세 목록 모두에서 두 RPM을 제외합니다. `Mold` 범위는 `cloudstack*`만 선택합니다. 기존 v2 및 OS 전체 ISO 경로도 사용하는 경우에는 각 실행기에 맞는 제외를 적용합니다.
- **Europa 신규 설치 장비**에서 Cockpit이나 agent를 갱신할 때는 게스트의 주 RPM과 agent의 버전 관계를 검사해야 합니다. 기존 `ablecube`가 특정 agent 버전을 요구하면 agent만 교체하는 트랜잭션이 실패할 수 있습니다. agent만 설치하는 역할은 필요한 파일과 그 제공 패키지를 먼저 확인합니다. 예를 들어 `shell/host/ccvm_bootstrap.sh`가 호출하는 `mold-alias-links.sh`는 agent RPM에 포함되지 않습니다.

코드 확인과 모의 검증에서 Diplo의 OS 전체 업데이트 요청이 `--include-cockpit`을 넘기는 것을 확인했습니다. 통합 v3 ISO에 두 RPM을 담되 역할 목록에서 제외한 모의 테스트에서는 호스트·SCVM·CCVM 모두 기존 `ablecube`를 유지했고, 새 agent 없이 지정한 다른 RPM만 업데이트했습니다. 실제 운영 ISO에 어떤 RPM이 들어 있는지와 현장의 설치 이력은 해당 ISO와 장비에서 확인해야 합니다.

## 4. 새 프로젝트 요구사항

### A. Diplo 기반 장비 · 최초 Europa 전환 및 후속 업데이트

1. **설치 이력과 표시 버전을 별도로 관리**합니다. 최초 전환 전에 Diplo 기반임을 확인해 기록하고, ISO 적용·설정 병합·재부팅·후속 업데이트에서도 이 기록을 보존합니다. 전환이 끝나면 표시 버전은 Europa로 갱신합니다. 다음 Europa ISO 적용 시에는 저장된 설치 이력에 따라 Diplo 기반 경로를 사용합니다.
2. **기존 Cockpit과 관리 패키지를 보존**합니다. 기존 Diplo 일반 유지보수, 최초 Europa 전환, 전환 후 Europa 업데이트에 모두 적용합니다. `host`, `scvm`, `ccvm`에서 `ablecube`, `ablecube-agent` 및 역할별 제외 목록의 RPM을 신규 설치·갱신·교체하지 않도록 합니다. 명시적 설치 대상과 의존성 후보에 같은 제외 조건을 적용하고, 최종 트랜잭션에 금지된 패키지 변경이 있는지 검사합니다. 추가 제외 대상은 실제 RPM 구성과 의존성을 확인해 목록으로 관리합니다.
3. **기존 환경에서 계속 실행**할 수 있어야 합니다. Diplo Cockpit 또는 ISO의 독립 실행 경로를 사용하고, 기존 관리 방식으로 접근 가능한 호스트·SCVM·CCVM에 허용된 패키지만 적용합니다. `cluster.json`, `ablestack.json`, SSH 신뢰 정보, 배포 완료 상태, Mold·스토리지·Wall 설정을 백업하고 보존합니다.
4. **완료 및 재개 조건**을 둡니다. 표시 버전과 실제로 갱신한 패키지, 제외한 관리 패키지의 보존 여부, 기존 Cockpit과 스토리지·VM·Mold·Wall 동작을 확인합니다. 일부 역할에서 실패하면 대상과 완료 지점을 기록해 재개 시 실제 상태를 다시 검사합니다. 데이터나 DB 변경이 포함된 경우의 복구 절차도 정의합니다.

### B. Europa 신규 설치 장비 · 표준 Europa → Europa 업데이트

1. **Europa 신규 설치 이력이 확인된 장비**에 적용합니다. 현재 버전과 ISO의 지원 시작 버전·대상 버전·아키텍처를 비교합니다. 화면에서 지원하는 범위와 각 역할의 설치·갱신 대상, 재부팅 여부를 실행 전에 보여줍니다.
2. **선택한 역할·범위만 적용**합니다. 역할별 RPM 허용 목록과 의존성 제한을 유지합니다. Cockpit 업데이트가 명시된 경우 주 RPM과 agent의 버전 일치를 확인합니다. agent 등록 정보와 권한·신뢰 설정을 보존하고, 기존 등록을 재사용합니다. 스토리지나 OS 관련 제외 정책은 대상 범위별로 정의합니다.
3. **기존 설치 유형을 처리**합니다. HCI의 로컬 SCVM과 HA CCVM, ABLESTACK-VM의 GFS2와 CCVM, Standalone의 로컬 스토리지와 CCVM을 구분합니다. HCI에 외부 GFS2가 함께 있는 경우 두 스토리지 상태를 검증합니다. 기존 클러스터의 Mold·Wall을 사용하는 연결 클러스터에서는 로컬과 외부 관리 대상을 구분하여 공용 CCVM을 중복 업데이트하지 않습니다.

### 공통 구현 기준

- **ISO와 대상 확인** · 매니페스트에 지원하는 설치 이력, 시작·대상 버전, 제품·아키텍처, 역할별 RPM 및 재부팅 요구를 선언합니다. 설치 이력 기록이 없는 기존 장비는 확인 가능한 설치·업데이트 이력으로 판별합니다. 설치 이력이 불명확하면 보호 대상 RPM의 변경을 보류합니다. 신뢰할 수 있는 배포 서명으로 패키지와 실행 코드를 검증하고, 실행 직전 설치 계획을 다시 확인합니다.
- **사전 검사와 실행 분리** · 사전 검사에서 RPM 트랜잭션, 접근 권한, 여유 공간, 필요한 서비스와 노드를 검사합니다. 실제 변경 대상·순서·예상 중단을 확인 화면에 표시합니다. 필요한 CCVM이 다른 호스트에 있거나 정지 상태면 해당 작업을 보류로 기록하고 실행할 위치와 조건을 안내합니다.
- **클러스터 단위 순서와 복구** · 동일 클러스터의 중복 업데이트 실행을 막고, Mold HA와 호스트 유지보수의 시작 전 상태를 기록합니다. 노드·스토리지 상태와 서비스 검증 결과를 보고 다음 호스트로 진행합니다. 실패하면 현재 상태, 남은 작업과 복구 조건을 표시하고 원래 상태와 검증 결과에 따라 HA·유지보수를 복원합니다.
- **UI·CLI 동작 일치** · 동일한 실행기와 정책 검사를 사용합니다. Cockpit은 역할별로 대기·진행·완료·실패·보류를 표시합니다. 실패는 `호스트 또는 VM`, `단계`, `원인`, `상세 로그 위치`를 먼저 보여줍니다. 시작·패키지 처리 완료·재부팅 대기·최종 완료를 구분합니다.
- **비밀정보 및 작업 지속성** · Mold 인증정보는 표준 입력 등 일시적인 채널로 전달합니다. 명령행·환경변수·저장 작업 요청·로그에서 제외합니다. 작업 실행과 상태 저장을 UI 연결과 분리해 Cockpit 재접속이나 호스트 재부팅 후 조회를 이어갑니다.
- **Tools와 기타 후처리** · 커널 또는 VM 펌웨어 호환성, Tools 설치 순서, 방화벽 상태 보존처럼 기존 OS 실행기에 들어 있는 동작을 목록화하고 각 경로의 적용 조건을 명시합니다.

## 5. 검증 항목과 구현 순서

| 검증 항목 | 통과 조건 |
| --- | --- |
| 기존 Diplo 유지보수 | 보호 대상 RPM이 매체에 있어도 호스트·SCVM·CCVM에서 기존 `ablecube` 보존 및 새 agent 미설치. ISO 유형별 정책과 의존성으로 요청된 경우 검증 |
| Diplo → Europa | 기존 Diplo 관리 방식으로 시작. 허용된 RPM만 적용되고 표시 버전은 Europa로 갱신되며 기존 Cockpit과 Diplo 설치 이력이 보존됨 |
| 전환한 장비의 Europa 후속 업데이트 | 재부팅 후 다음 Europa ISO를 적용해도 세 역할 모두 Diplo 기반 제외 정책이 적용됨. 동일한 표시 버전의 Europa 신규 설치 장비와 판정 결과를 비교 |
| 표준 Europa → Europa | Europa 신규 설치 장비에서 일반 패치와 명시적 Cockpit·agent 동시 갱신을 각각 확인. 기존 등록 정보와 배포 완료 상태 보존 |
| 설치 유형 | 최소 HCI 3대, VM 1대와 다중 노드, Standalone 1대. HCI+GFS2와 공용 Mold·Wall도 적용 범위 확인 |
| 중단과 재실행 | RPM 의존성 불일치, 오프라인 노드, 방화벽·서비스 복원 실패, 원격 CCVM, 브라우저 종료, 재부팅 대기, 작업 중복 실행의 처리 확인 |
| 서비스 최종 검증 | 패키지 버전, Cockpit 재접속, 해당 설치 환경의 관리 통신, 스토리지 상태, VM 배치, Mold·Wall 상태 및 필요 시 Tools 후속 설치 확인 |

먼저 설치 이력과 표시 버전을 별도로 저장하고 판정하는 방법을 정합니다. Diplo 유지보수와 최초 전환, 전환 후 후속 업데이트에서 같은 금지 조건이 적용되는지 회귀 테스트로 고정하고, 동일한 실행기에서 Europa 신규 설치 장비의 표준 업데이트를 검증합니다.

이번 소스 확인에서 기존 `test_ablestack_update.py`는 Diplo 42개와 Europa 46개, ISO `test_package_policy.py`는 6개가 통과했습니다. 이 결과의 범위는 현재 코드와 모의 패키지 처리입니다. 신규 경로는 격리된 설치 환경에서 현재 운영 버전과 출시할 ISO를 조합한 검증이 필요합니다.
