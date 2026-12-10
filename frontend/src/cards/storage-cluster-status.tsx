import React from "react";
import {
  Card,
  CardHeader,
  CardTitle,
  CardBody,
  Button,
  Dropdown,
  DropdownGroup,
  DropdownList,
  DropdownItem,
  MenuToggle,
} from "@patternfly/react-core";
import {
  SearchIcon,
} from "@patternfly/react-icons";

import ClvmDiskActionModal from "./clvm-disk-action-modal";
import type { ClvmDiskAction } from "./clvm-disk-action-modal";
import StorageClusterHealthChecksModal from "./storage-cluster-health-checks-modal";
import WwnListModal from "./wwn-list-modal";
import CheckedConfirmActionModal from "../components/common/CheckedConfirmActionModal";
import MaintenanceModeConfirmModal from "../components/common/MaintenanceModeConfirmModal";
import type { MaintenanceModeAction } from "../components/common/MaintenanceModeConfirmModal";
import ActionProgressModal from "../components/common/ActionProgressModal";
import type { ActionProgressPhase } from "../components/common/ActionProgressModal";
import { useStatusPolling } from "../hooks/useStatusPolling";
import {
  fetchStorageClusterStatus,
  STORAGE_CLUSTER_STATUS_FALLBACK,
  type StorageClusterStatusData,
  updateStorageClusterMaintenanceMode,
} from "../services/api/storage-cluster-status";
import {
  formatMultipathSyncAction,
  formatMultipathSyncCompletedMessage,
  formatMultipathSyncProgressMessage,
  runMultipathSync,
  type MultipathSyncAction,
} from "../services/api/multipath-sync";
import { fetchDiskInventory, type DiskInventoryOption } from "../services/api/inventory";
import {
  createClvmDisks,
  deleteClvmDisks,
  listClvmDisks,
  type ClvmDisk,
} from "../services/api/card-actions";
import {
  DotStatus,
  clusterStatusMeta,
  InfoGrid,
  InfoItem,
  StatusCardFooter,
  StatusCardHeading,
  StorageCapacitySummary,
} from "./status-card-layout";
import "./status-card.scss";

export default function StorageClusterStatus({ pollingEnabled = true, readOnly = false, showCurrentStatus = false }: { pollingEnabled?: boolean; readOnly?: boolean; showCurrentStatus?: boolean }) {
  const [isOpen, setIsOpen] = React.useState(false);
  const [isMaintenance, setIsMaintenance] = React.useState(false);
  const [maintenanceModeToConfirm, setMaintenanceModeToConfirm] =
    React.useState<MaintenanceModeAction | null>(null);
  const [maintenanceProgress, setMaintenanceProgress] = React.useState<{
    isOpen: boolean;
    phase: ActionProgressPhase;
    message: string;
  }>({
    isOpen: false,
    phase: "running",
    message: "",
  });
  const [multipathProgress, setMultipathProgress] = React.useState<{
    isOpen: boolean;
    title: string;
    phase: ActionProgressPhase;
    message: string;
  }>({
    isOpen: false,
    title: "외부 스토리지 동기화",
    phase: "running",
    message: "",
  });
  const [isExternalStorageSyncModalOpen, setIsExternalStorageSyncModalOpen] = React.useState(false);
  const [isExternalStorageRescanModalOpen, setIsExternalStorageRescanModalOpen] = React.useState(false);
  const [clvmDiskAction, setClvmDiskAction] = React.useState<ClvmDiskAction | null>(null);
  const [isWwnListModalOpen, setIsWwnListModalOpen] = React.useState(false);
  const [isHealthChecksModalOpen, setIsHealthChecksModalOpen] = React.useState(false);
  const [availableDisks, setAvailableDisks] = React.useState<DiskInventoryOption[]>([]);
  const [clvmDisks, setClvmDisks] = React.useState<ClvmDisk[]>([]);
  const [isDiskListLoading, setIsDiskListLoading] = React.useState(false);
  const [clvmProgress, setClvmProgress] = React.useState<{
    isOpen: boolean;
    title: string;
    phase: ActionProgressPhase;
    message: string;
  }>({ isOpen: false, title: "", phase: "running", message: "" });

  const handleStatusLoad = React.useCallback((nextData: StorageClusterStatusData) => {
    setIsMaintenance(nextData.maintenanceStatus);
  }, []);
  const handleStatusError = React.useCallback((error: unknown) => {
    console.error("storage cluster status API error:", error);
    setIsMaintenance(false);
  }, []);
  const { data, isCollecting, refresh } = useStatusPolling({
    fetcher: fetchStorageClusterStatus,
    fallback: STORAGE_CLUSTER_STATUS_FALLBACK,
    enabled: pollingEnabled,
    onSuccess: handleStatusLoad,
    onError: handleStatusError,
  });

  const statusMeta = clusterStatusMeta(data.clusterStatus, isCollecting);

  const isClusterUnknown = data.clusterStatus === "N/A" || data.clusterStatus === "";
  const canOpenHealthChecks =
    !isCollecting && !isClusterUnknown && data.clusterStatus !== "HEALTH_OK";

  const onSelect = () => setIsOpen(false);

  const openMaintenanceModeModal = (mode: MaintenanceModeAction) => {
    setMaintenanceModeToConfirm(mode);
    setIsOpen(false);
  };

  const closeMaintenanceModeModal = () => {
    setMaintenanceModeToConfirm(null);
  };

  const confirmMaintenanceModeChange = async () => {
    if (!maintenanceModeToConfirm) return;

    const mode = maintenanceModeToConfirm;
    const isNextMaintenance = mode === "set";
    const actionLabel = isNextMaintenance ? "설정" : "해제";

    setMaintenanceModeToConfirm(null);
    setMaintenanceProgress({
      isOpen: true,
      phase: "running",
      message: "스토리지 클러스터 유지보수모드 변경중입니다.",
    });

    try {
      await updateStorageClusterMaintenanceMode(mode);
      sessionStorage.setItem(
        "storage_cluster_maintenance_status",
        String(isNextMaintenance)
      );
      setIsMaintenance(isNextMaintenance);
      setMaintenanceProgress({
        isOpen: true,
        phase: "success",
        message: `스토리지 클러스터 유지보수 모드 ${actionLabel}이 완료되었습니다.`,
      });
    } catch (error) {
      console.error("storage cluster maintenance mode update API error:", error);
      setMaintenanceProgress({
        isOpen: true,
        phase: "error",
        message: error instanceof Error
          ? error.message
          : "스토리지 클러스터 유지보수 모드 변경 요청에 실패했습니다.",
      });
    }
  };

  const closeMaintenanceProgressModal = () => {
    setMaintenanceProgress((prev) => ({ ...prev, isOpen: false }));
  };

  const openExternalStorageSyncModal = () => {
    setIsExternalStorageSyncModalOpen(true);
    setIsOpen(false);
  };

  const closeExternalStorageSyncModal = () => {
    setIsExternalStorageSyncModalOpen(false);
  };

  const runExternalStorageAction = async (action: MultipathSyncAction) => {
    const title = formatMultipathSyncAction(action);

    setMultipathProgress({
      isOpen: true,
      title,
      phase: "running",
      message: formatMultipathSyncProgressMessage(action),
    });

    try {
      await runMultipathSync(action);

      setMultipathProgress({
        isOpen: true,
        title,
        phase: "success",
        message: formatMultipathSyncCompletedMessage(action),
      });
    } catch (error) {
      console.error("multipath sync API error:", error);
      setMultipathProgress({
        isOpen: true,
        title,
        phase: "error",
        message: error instanceof Error
          ? error.message
          : `${title}에 실패했습니다.`,
      });
    }
  };

  const closeMultipathProgressModal = () => {
    setMultipathProgress((prev) => ({ ...prev, isOpen: false }));
  };

  const confirmExternalStorageSync = () => {
    setIsExternalStorageSyncModalOpen(false);
    void runExternalStorageAction("sync");
  };

  const openExternalStorageRescanModal = () => {
    setIsExternalStorageRescanModalOpen(true);
    setIsOpen(false);
  };

  const closeExternalStorageRescanModal = () => {
    setIsExternalStorageRescanModalOpen(false);
  };

  const confirmExternalStorageRescan = () => {
    setIsExternalStorageRescanModalOpen(false);
    void runExternalStorageAction("rescan");
  };

  const openClvmDiskActionModal = async (action: ClvmDiskAction) => {
    setClvmDiskAction(action);
    setIsOpen(false);
    setIsDiskListLoading(true);
    try {
      const [inventory, configured] = await Promise.all([
        action === "add" ? fetchDiskInventory("gfs") : Promise.resolve([]),
        listClvmDisks(),
      ]);
      setAvailableDisks(inventory);
      setClvmDisks(configured);
    } catch (error) {
      setClvmProgress({
        isOpen: true,
        title: "CLVM 디스크 목록 조회",
        phase: "error",
        message: error instanceof Error ? error.message : "CLVM 디스크 목록 조회에 실패했습니다.",
      });
      setClvmDiskAction(null);
    } finally {
      setIsDiskListLoading(false);
    }
  };

  const closeClvmDiskActionModal = () => {
    setClvmDiskAction(null);
  };

  const confirmClvmDiskAction = (action: Exclude<ClvmDiskAction, "info">, selectedIds: string[]) => {
    setClvmDiskAction(null);
    const title = action === "add" ? "CLVM 디스크 추가" : "CLVM 디스크 삭제";
    setClvmProgress({ isOpen: true, title, phase: "running", message: `${title} 작업을 실행하고 있습니다.` });
    const request = action === "add"
      ? createClvmDisks(selectedIds)
      : deleteClvmDisks(clvmDisks.filter((disk) => selectedIds.includes(disk.vgName)));
    void request.then(async () => {
      await refresh();
      setClvmProgress({ isOpen: true, title, phase: "success", message: `${title}가 완료되었습니다.` });
    }).catch((error) => {
      setClvmProgress({
        isOpen: true,
        title,
        phase: "error",
        message: error instanceof Error ? error.message : `${title}에 실패했습니다.`,
      });
    });
  };

  const openWwnListModal = () => {
    setIsWwnListModalOpen(true);
    setIsOpen(false);
  };

  const closeWwnListModal = () => {
    setIsWwnListModalOpen(false);
  };

  const closeHealthChecksModal = () => {
    setIsHealthChecksModalOpen(false);
  };

  return (
    <Card className="ct-status-card">
      <CardHeader
        className="ct-status-card__header"
        actions={{
          actions: !readOnly && (
            <Dropdown
              className="ct-status-card__dropdown"
              isOpen={isOpen}
              onSelect={onSelect}
              onOpenChange={setIsOpen}
              popperProps={{ placement: "bottom-end", preventOverflow: true }}
              toggle={(toggleRef) => (
                <MenuToggle
                  ref={toggleRef}
                  variant="plain"
                  aria-expanded={isOpen}
                  aria-label={isOpen ? "카드 메뉴 닫기" : "카드 메뉴 열기"}
                  onClick={() => setIsOpen(!isOpen)}
                >
                  <span
                    className={`ct-status-card__menu-arrow${isOpen ? " ct-status-card__menu-arrow--open" : ""}`}
                    aria-hidden="true"
                  />
                </MenuToggle>
              )}
            >
              <DropdownList>
                <DropdownGroup label="운영 모드" className="ct-status-card__menu-group">
                  <DropdownItem
                    isDisabled={isMaintenance}
                    onClick={() => openMaintenanceModeModal("set")}
                  >
                    유지보수 모드 설정
                  </DropdownItem>

                  <DropdownItem
                    isDisabled={!isMaintenance}
                    onClick={() => openMaintenanceModeModal("unset")}
                  >
                    유지보수 모드 해제
                  </DropdownItem>
                </DropdownGroup>

                <DropdownGroup label="외부 스토리지" className="ct-status-card__menu-group">
                  <DropdownItem
                    onClick={openExternalStorageSyncModal}
                  >
                    외부 스토리지 동기화
                  </DropdownItem>

                  <DropdownItem
                    onClick={openExternalStorageRescanModal}
                  >
                    외부 스토리지 재검색
                  </DropdownItem>
                </DropdownGroup>

                <DropdownGroup label="디스크 / WWN" className="ct-status-card__menu-group">
                  <DropdownItem
                    onClick={() => openClvmDiskActionModal("add")}
                  >
                    CLVM 디스크 추가
                  </DropdownItem>
                  <DropdownItem
                    onClick={() => openClvmDiskActionModal("delete")}
                  >
                    CLVM 디스크 삭제
                  </DropdownItem>
                  <DropdownItem
                    onClick={() => openClvmDiskActionModal("info")}
                  >
                    CLVM 디스크 정보
                  </DropdownItem>
                  <DropdownItem
                    onClick={openWwnListModal}
                  >
                    WWN 목록 조회
                  </DropdownItem>
                </DropdownGroup>
              </DropdownList>
            </Dropdown>
          ),
        }}
      >
        <CardTitle>
          <StatusCardHeading
            icon={<span className="ct-status-card__emoji" aria-hidden="true">🗄</span>}
            title="스토리지센터 클러스터 상태"
            subtitle="Glue Cluster"
            tone="storage"
          />
        </CardTitle>
      </CardHeader>

      <CardBody>
        <InfoGrid>
          <InfoItem label="클러스터 상태">
              <span className="ct-health-status">
                <DotStatus tone={statusMeta.color}>
                  {statusMeta.label}
                </DotStatus>
                {canOpenHealthChecks ? (
                  <Button
                    variant="plain"
                    aria-label="스토리지 클러스터 Health 상세 보기"
                    className="ct-health-detail-button"
                    onClick={() => setIsHealthChecksModalOpen(true)}
                  >
                    <SearchIcon aria-hidden="true" />
                  </Button>
                ) : null}
              </span>
          </InfoItem>
          <InfoItem label="스토리지 풀">{data.storagePools}</InfoItem>
          <InfoItem label="게이트웨이" full>{data.gatewayStatus}</InfoItem>
          <InfoItem label="관리데몬" full>{data.daemonStatus}</InfoItem>
          <InfoItem label="디스크" full>{data.diskStatus}</InfoItem>
        </InfoGrid>

        <StorageCapacitySummary
          replicaSize={data.replicaSize}
          total={data.storageTotalCapacity}
          usable={data.storageUsableCapacity}
          available={data.storageAvailableCapacity}
          used={data.storageUsedCapacity}
          usagePercentage={data.storageUsagePercentage}
        />
        {data.poolCapacities.length > 0 && (
          <details className="ct-status-card__pool-capacity">
            <summary>풀별 용량</summary>
            <div className="ct-status-card__pool-capacity-scroll">
              <table aria-label="풀별 용량">
                <thead>
                  <tr>
                    <th scope="col">풀 이름</th>
                    <th scope="col">보호 방식</th>
                    <th scope="col">저장량</th>
                    <th scope="col">추가 쓰기 가능 용량</th>
                  </tr>
                </thead>
                <tbody>
                  {data.poolCapacities.map((pool) => (
                    <tr key={pool.name}>
                      <th scope="row">{pool.name}</th>
                      <td>{pool.protection}</td>
                      <td>{pool.stored}</td>
                      <td>{pool.available}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </CardBody>

      <StatusCardFooter
        name="스토리지센터 클러스터"
        kind="cluster"
        status={statusMeta}
        isCollecting={isCollecting}
        showCurrentStatus={showCurrentStatus}
      />

      <MaintenanceModeConfirmModal
        isOpen={maintenanceModeToConfirm !== null}
        mode={maintenanceModeToConfirm ?? "set"}
        subject="스토리지 클러스터"
        onClose={closeMaintenanceModeModal}
        onConfirm={confirmMaintenanceModeChange}
      />

      <ActionProgressModal
        isOpen={maintenanceProgress.isOpen}
        title="스토리지 클러스터 유지보수 모드 변경"
        phase={maintenanceProgress.phase}
        message={maintenanceProgress.message}
        onClose={closeMaintenanceProgressModal}
      />

      <StorageClusterHealthChecksModal
        isOpen={isHealthChecksModalOpen}
        checks={data.healthChecks}
        onClose={closeHealthChecksModal}
      />

      <CheckedConfirmActionModal
        isOpen={isExternalStorageSyncModalOpen}
        title="외부 스토리지 동기화"
        message="동기화를 진행하시겠습니까?"
        warning="해당 장치는 반드시 이중화되어 있어야 합니다. 만약 싱글 패스로 구성되어 있다면 실행하지 마세요."
        checkLabel="외부 스토리지 설정 확인"
        onClose={closeExternalStorageSyncModal}
        onConfirm={confirmExternalStorageSync}
      />

      <CheckedConfirmActionModal
        isOpen={isExternalStorageRescanModalOpen}
        title="외부 스토리지 재검색"
        message="재검색을 진행하시겠습니까?"
        warning="외부 스토리지를 먼저 연결해주시기 바랍니다. 스토리지에서 연결이 정상적으로 확인된 후, 작업을 진행해주시기 바랍니다."
        checkLabel="외부 스토리지 연결 확인"
        onClose={closeExternalStorageRescanModal}
        onConfirm={confirmExternalStorageRescan}
      />

      <ActionProgressModal
        isOpen={multipathProgress.isOpen}
        title={multipathProgress.title}
        phase={multipathProgress.phase}
        message={multipathProgress.message}
        onClose={closeMultipathProgressModal}
      />

      <ClvmDiskActionModal
        action={clvmDiskAction}
        isOpen={clvmDiskAction !== null}
        availableDisks={availableDisks}
        clvmDisks={clvmDisks}
        isLoading={isDiskListLoading}
        onClose={closeClvmDiskActionModal}
        onConfirm={confirmClvmDiskAction}
      />

      <WwnListModal
        isOpen={isWwnListModalOpen}
        onClose={closeWwnListModal}
      />

      <ActionProgressModal
        isOpen={clvmProgress.isOpen}
        title={clvmProgress.title}
        phase={clvmProgress.phase}
        message={clvmProgress.message}
        onClose={() => setClvmProgress((current) => ({ ...current, isOpen: false }))}
      />
    </Card>
  );
}
