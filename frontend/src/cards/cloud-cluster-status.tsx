import React from "react";
import {
  Card,
  CardHeader,
  CardTitle,
  CardBody,
  Dropdown,
  DropdownGroup,
  DropdownList,
  DropdownItem,
  Label,
  MenuToggle,
} from "@patternfly/react-core";
import { Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import CloudClusterMigrationModal from "./cloud-cluster-migration-modal";
import ActionProgressModal from "../components/common/ActionProgressModal";
import type { ActionProgressPhase } from "../components/common/ActionProgressModal";
import ConfirmActionModal from "../components/common/ConfirmActionModal";
import { useStatusPolling } from "../hooks/useStatusPolling";
import {
  CLOUD_CLUSTER_STATUS_FALLBACK,
  controlCloudCenterVm,
  controlCloudClusterPcs,
  fetchCloudClusterStatus,
} from "../services/api/cloud-cluster-status";
import {
  DotStatus,
  clusterStatusMeta,
  InfoGrid,
  InfoItem,
  StatusCardFooter,
  StatusCardHeading,
} from "./status-card-layout";
import "./status-card.scss";

const VISIBLE_NODE_ROWS = 5;

type CloudClusterConfirmAction =
  | "start"
  | "stop"
  | "cleanup";

const CLOUD_CLUSTER_ACTIONS: Record<
CloudClusterConfirmAction,
{ title: string; message: string; confirmLabel?: string }
> = {
  start: {
    title: "클라우드센터VM 시작",
    message: "클라우드센터VM을 시작하시겠습니까?",
  },
  stop: {
    title: "클라우드센터VM 정지",
    message: "클라우드센터VM을 정지하시겠습니까?",
  },
  cleanup: {
    title: "클라우드센터 클러스터 클린업",
    message: "클라우드센터 클러스터를 클린업하시겠습니까?",
  },
};

const serviceStatuses: Record<string, { tone: string; label: string }> = {
  active: { tone: "green", label: "실행 중" },
  inactive: { tone: "orange", label: "정지" },
  failed: { tone: "red", label: "실패" },
  activating: { tone: "orange", label: "시작 중" },
  deactivating: { tone: "orange", label: "정지 중" },
  reloading: { tone: "orange", label: "다시 로드 중" },
};

function ClusterServiceStatus({ state }: { state?: string }) {
  const status = serviceStatuses[state ?? ""];
  return <DotStatus tone={status?.tone ?? "grey"}>{status?.label ?? "확인 불가"}</DotStatus>;
}

const fenceDeviceStatuses: Record<string, { tone: string; label: string }> = {
  Started: { tone: "green", label: "실행 중" },
  Stopped: { tone: "orange", label: "정지" },
  Failed: { tone: "red", label: "실패" },
  Blocked: { tone: "red", label: "차단" },
};

interface CloudClusterStatusProps {
  pollingEnabled?: boolean;
  readOnly?: boolean;
  existingCenterOwner?: string;
  onReadyChange?: (ready: boolean) => void;
}

export default function CloudClusterStatus({ pollingEnabled = true, readOnly = false, existingCenterOwner, onReadyChange }: CloudClusterStatusProps) {
  const [isOpen, setIsOpen] = React.useState(false);
  const [confirmAction, setConfirmAction] = React.useState<CloudClusterConfirmAction | null>(null);
  const [isMigrationModalOpen, setIsMigrationModalOpen] = React.useState(false);
  const [actionProgress, setActionProgress] = React.useState<{
    isOpen: boolean;
    title: string;
    phase: ActionProgressPhase;
    message: string;
  }>({ isOpen: false, title: "", phase: "running", message: "" });

  const handleStatusError = React.useCallback((error: unknown) => {
    console.error("cloud cluster status API error:", error);
  }, []);
  const { data, isCollecting, refresh } = useStatusPolling({
    fetcher: fetchCloudClusterStatus,
    fallback: CLOUD_CLUSTER_STATUS_FALLBACK,
    enabled: pollingEnabled,
    onError: handleStatusError,
  });

  const statusMeta = clusterStatusMeta(data.clusterStatus, isCollecting);

  const isActionRunning = actionProgress.isOpen && actionProgress.phase === "running";
  const isClusterReady = data.clusterStatus === "HEALTH_OK" && data.nodeStatus !== "N/A";
  const isCloudVmRunning = data.resourceStatus === "실행중";
  const canStartCloudVm = data.resourceStatus === "정지"
    && (data.clusterStatus === "HEALTH_OK" || data.clusterStatus === "HEALTH_WARN")
    && data.onlineNodes.includes(data.currentDc);
  const migrationNodes = data.onlineNodes.filter((node) => node !== data.executionNode);
  const currentConfirmAction = confirmAction ? CLOUD_CLUSTER_ACTIONS[confirmAction] : null;
  const hostnames = new Map(data.nodes.map(node => [node.name, node.hostname]));
  const executionNode = existingCenterOwner ? "" : data.executionNode;
  const nodeTableContainer = React.useRef<HTMLDivElement>(null);
  const scrollableNodes = data.nodes.length > VISIBLE_NODE_ROWS;

  React.useLayoutEffect(() => {
    const container = nodeTableContainer.current;
    if (!scrollableNodes || !container) return;

    const table = container.querySelector("table");
    if (!table?.tHead) return;
    const header = table.tHead;
    const rows = Array.from(table.tBodies[0].rows).slice(0, VISIBLE_NODE_ROWS);
    const updateHeight = () => {
      const rowsHeight = rows.reduce((height, row) => height + row.getBoundingClientRect().height, 0);
      const containerEdges = container.offsetHeight - container.clientHeight;
      const height = Math.ceil(header.getBoundingClientRect().height + rowsHeight + containerEdges);
      container.style.setProperty("--ct-host-node-table-height", `${height}px`);
    };

    updateHeight();
    const observer = new ResizeObserver(updateHeight);
    [header, ...rows].forEach(element => observer.observe(element));
    return () => observer.disconnect();
  }, [data.nodes, scrollableNodes]);

  React.useEffect(() => {
    onReadyChange?.(isClusterReady);
    return () => onReadyChange?.(false);
  }, [isClusterReady, onReadyChange]);

  const onSelect = () => setIsOpen(false);

  const openConfirmActionModal = (action: CloudClusterConfirmAction) => {
    setConfirmAction(action);
    setIsOpen(false);
  };

  const closeConfirmActionModal = () => {
    setConfirmAction(null);
  };

  const errorMessage = (error: unknown) => error instanceof Error
    ? error.message
    : "요청을 처리하지 못했습니다.";

  const runAction = async (
    title: string,
    runningMessage: string,
    successMessage: string,
    action: () => Promise<unknown>
  ) => {
    setActionProgress({ isOpen: true, title, phase: "running", message: runningMessage });

    try {
      await action();
      await refresh();
      setActionProgress({ isOpen: true, title, phase: "success", message: successMessage });
    } catch (error) {
      const message = errorMessage(error);
      setActionProgress({ isOpen: true, title, phase: "error", message });
    }
  };

  const confirmCloudClusterAction = async () => {
    if (!confirmAction || (confirmAction === "start" && !canStartCloudVm)) return;

    const action = confirmAction;
    const request = action === "start"
      ? () => controlCloudCenterVm("start")
      : action === "stop"
        ? () => controlCloudCenterVm("stop")
        : () => controlCloudClusterPcs("cleanup");
    const messages = {
      start: ["클라우드센터VM을 시작하고 있습니다.", "클라우드센터VM 시작 요청이 완료되었습니다."],
      stop: ["클라우드센터VM을 정지하고 있습니다.", "클라우드센터VM 정지 요청이 완료되었습니다."],
      cleanup: ["클라우드센터 클러스터를 클린업하고 있습니다.", "클라우드센터 클러스터 클린업이 완료되었습니다."],
    } as const;

    setConfirmAction(null);
    await runAction(CLOUD_CLUSTER_ACTIONS[action].title, messages[action][0], messages[action][1], request);
  };

  const openMigrationModal = () => {
    setIsMigrationModalOpen(true);
    setIsOpen(false);
  };

  const closeMigrationModal = () => {
    setIsMigrationModalOpen(false);
  };

  const confirmMigration = async (targetNode: string) => {
    setIsMigrationModalOpen(false);
    await runAction(
      "클라우드센터VM 마이그레이션",
      "클라우드센터VM을 마이그레이션하고 있습니다.",
      `클라우드센터VM을 ${targetNode} 노드로 마이그레이션했습니다.`,
      () => controlCloudClusterPcs("move", targetNode)
    );
  };

  const closeActionProgressModal = () => {
    setActionProgress((current) => ({ ...current, isOpen: false }));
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
                  isDisabled={isActionRunning}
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
                <DropdownGroup label="VM 제어" className="ct-status-card__menu-group">
                  <DropdownItem
                    isDisabled={!canStartCloudVm}
                    onClick={() => openConfirmActionModal("start")}
                  >
                    클라우드센터VM 시작
                  </DropdownItem>

                  <DropdownItem
                    isDisabled={!isClusterReady || !isCloudVmRunning}
                    onClick={() => openConfirmActionModal("stop")}
                  >
                    클라우드센터VM 정지
                  </DropdownItem>

                  <DropdownItem
                    isDisabled={!isClusterReady || !isCloudVmRunning}
                    onClick={openMigrationModal}
                  >
                    클라우드센터VM 마이그레이션
                  </DropdownItem>
                </DropdownGroup>

                <DropdownGroup label="클러스터 관리" className="ct-status-card__menu-group">
                  <DropdownItem
                    isDisabled={!isClusterReady}
                    onClick={() => openConfirmActionModal("cleanup")}
                  >
                    클라우드센터 클러스터 클린업
                  </DropdownItem>

                </DropdownGroup>
              </DropdownList>
            </Dropdown>
          ),
        }}
      >
        <CardTitle>
          <StatusCardHeading
            icon={<span className="ct-status-card__emoji" aria-hidden="true">☁</span>}
            title="호스트 클러스터 상태"
            subtitle="Host Cluster"
            tone="cloud"
          />
        </CardTitle>
      </CardHeader>

      <CardBody className="ct-status-card__host-body">
        <InfoGrid className="ct-status-card__host-summary">
          <InfoItem label="클러스터 상태">
            <DotStatus tone={statusMeta.color}>{statusMeta.label}</DotStatus>
          </InfoItem>
          <InfoItem label="온라인 노드">
            {data.nodes.length ? `${data.onlineNodes.length} / ${data.nodes.length}` : "확인 불가"}
          </InfoItem>
          {existingCenterOwner ? <InfoItem label="클라우드센터 운영 클러스터">{existingCenterOwner}</InfoItem> :
            <InfoItem label="CCVM 상태">
              <DotStatus tone={isCloudVmRunning ? "green" : data.resourceStatus === "정지" ? "red" : "grey"}>
                {isCloudVmRunning ? "실행 중" : data.resourceStatus === "정지" ? "정지" : "확인 불가"}
              </DotStatus>
            </InfoItem>}
        </InfoGrid>

        <section aria-labelledby={scrollableNodes ? undefined : "ct-host-cluster-nodes-heading"}>
          <h3 id="ct-host-cluster-nodes-heading" className="ct-status-card__host-subheading">노드 구성</h3>
          {data.nodes.length ? (
            <div
              ref={nodeTableContainer}
              className={scrollableNodes ? "ct-status-card__host-table ct-status-card__host-table--scrollable" : "ct-status-card__host-table"}
              tabIndex={scrollableNodes ? 0 : undefined}
              role={scrollableNodes ? "region" : undefined}
              aria-labelledby={scrollableNodes ? "ct-host-cluster-nodes-heading" : undefined}
            >
              <Table
                role="table"
                aria-labelledby="ct-host-cluster-nodes-heading"
                variant="compact"
                isStickyHeader={scrollableNodes}
                gridBreakPoint={scrollableNodes ? "" : undefined}
              >
                <Thead>
                  <Tr><Th>호스트명</Th><Th>클러스터 IP</Th><Th>상태</Th><Th>역할</Th></Tr>
                </Thead>
                <Tbody>
                  {data.nodes.map(node => (
                    <Tr key={node.name}>
                      <Td dataLabel="호스트명">{node.hostname || node.name}</Td>
                      <Td dataLabel="클러스터 IP" className="ct-status-card__info-value--mono">{node.ip || "—"}</Td>
                      <Td dataLabel="상태"><DotStatus tone={node.online ? "green" : "red"}>{node.online ? "온라인" : "오프라인"}</DotStatus></Td>
                      <Td dataLabel="역할">
                        {node.name === executionNode || node.name === data.currentDc ? (
                          <div className="ct-status-card__host-roles">
                            {node.name === executionNode && <Label color="blue" isCompact>CCVM 실행</Label>}
                            {node.name === data.currentDc && <Label color="purple" isCompact>클러스터 마스터(DC)</Label>}
                          </div>
                        ) : "—"}
                      </Td>
                    </Tr>
                  ))}
                </Tbody>
              </Table>
            </div>
          ) : <p>노드 정보를 확인할 수 없습니다.</p>}
        </section>

        <details className="ct-status-card__host-details">
          <summary>클러스터 상세</summary>
          {data.statusNode && <p className="ct-status-card__host-query-node">서비스 조회 호스트 {data.statusNode}</p>}
          <InfoGrid className="ct-status-card__host-summary">
            <InfoItem label="클러스터 리소스 관리 (Pacemaker)"><ClusterServiceStatus state={data.services.pacemaker} /></InfoItem>
            <InfoItem label="클러스터 통신 (Corosync)"><ClusterServiceStatus state={data.services.corosync} /></InfoItem>
            <InfoItem label="장애 호스트 격리 (펜싱)">
              <DotStatus tone={data.fencing?.enabled == null ? "grey" : data.fencing.enabled ? "green" : "orange"}>
                {data.fencing?.enabled == null ? "확인 불가" : data.fencing.enabled ? "활성화" : "비활성화"}
              </DotStatus>
            </InfoItem>
          </InfoGrid>
          {data.fencing && (
            data.fencing.devices.length ? (
              <section aria-labelledby="ct-host-fencing-heading">
                <h3 id="ct-host-fencing-heading" className="ct-status-card__host-subheading">호스트 펜싱 장치</h3>
                <div className="ct-status-card__host-table">
                  <Table role="table" aria-labelledby="ct-host-fencing-heading" variant="compact">
                    <Thead>
                      <Tr><Th>펜싱 장치</Th><Th>에이전트</Th><Th>실행 호스트</Th><Th>상태</Th></Tr>
                    </Thead>
                    <Tbody>
                      {data.fencing.devices.map(device => {
                        const hosts = device.running_nodes?.map(node => hostnames.get(node) || node).join(", ");
                        const status = fenceDeviceStatuses[device.role];
                        return (
                          <Tr key={device.name}>
                            <Td dataLabel="펜싱 장치">{device.name}</Td>
                            <Td dataLabel="에이전트">{device.agent}</Td>
                            <Td dataLabel="실행 호스트">{hosts || (device.role === "Stopped" ? "—" : "확인 불가")}</Td>
                            <Td dataLabel="상태"><DotStatus tone={status?.tone ?? "grey"}>{status?.label ?? "확인 불가"}</DotStatus></Td>
                          </Tr>
                        );
                      })}
                    </Tbody>
                  </Table>
                </div>
              </section>
            ) : data.fencing.enabled !== false && (
              <p className="ct-status-card__host-query-node">등록된 펜싱 장치 없음</p>
            )
          )}
        </details>
      </CardBody>

      <StatusCardFooter
        name="호스트 클러스터"
        kind="cluster"
        status={statusMeta}
        isCollecting={isCollecting}
      />

      {currentConfirmAction && (
        <ConfirmActionModal
          isOpen={confirmAction !== null}
          title={currentConfirmAction.title}
          message={currentConfirmAction.message}
          confirmLabel={currentConfirmAction.confirmLabel}
          confirmDisabled={confirmAction === "start" && !canStartCloudVm}
          onClose={closeConfirmActionModal}
          onConfirm={confirmCloudClusterAction}
        />
      )}

      <CloudClusterMigrationModal
        isOpen={isMigrationModalOpen}
        nodes={migrationNodes}
        onClose={closeMigrationModal}
        onConfirm={confirmMigration}
      />

      <ActionProgressModal
        isOpen={actionProgress.isOpen}
        title={actionProgress.title}
        phase={actionProgress.phase}
        message={actionProgress.message}
        onClose={closeActionProgressModal}
      />
    </Card>
  );
}
