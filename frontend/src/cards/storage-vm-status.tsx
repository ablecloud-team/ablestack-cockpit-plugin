import React from "react";
import {
  Card,
  CardHeader,
  CardTitle,
  CardBody,
  CardFooter,
  Dropdown,
  DropdownGroup,
  DropdownList,
  DropdownItem,
  MenuToggle,
  Button,
  Content,
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
} from "@patternfly/react-core";
import { StatusLoadingMessage } from "./status-loading";
import ConfirmActionModal from "../components/common/ConfirmActionModal";
import VmResourceUpdateModal from "../components/common/VmResourceUpdateModal";
import ActionProgressModal from "../components/common/ActionProgressModal";
import type { ActionProgressPhase } from "../components/common/ActionProgressModal";
import { useStatusPolling } from "../hooks/useStatusPolling";
import {
  fetchStorageVmStatus,
  STORAGE_VM_STATUS_FALLBACK,
} from "../services/api/storage-vm-status";
import {
  controlStorageVm,
  restoreStorageVm,
  updateStorageVmResources,
} from "../services/api/card-actions";
import {
  CardDivider,
  compactDiskUsage,
  DotStatus,
  vmStatusMeta,
  InfoGrid,
  InfoItem,
  NicGroup,
  nicName,
  statusIpWithPrefix,
  StatusCardHeading,
  stripStatusLabel,
  UsageProgress,
} from "./status-card-layout";
import "./status-card.scss";

type StorageVmAction = "start" | "stop" | "delete";

const STORAGE_VM_ACTIONS: Record<StorageVmAction, { title: string; message: string; confirmLabel?: string }> = {
  start: {
    title: "스토리지 센터 가상머신 상태 변경",
    message: "스토리지 센터 가상머신을 '시작' 하시겠습니까?",
    confirmLabel: "시작",
  },
  stop: {
    title: "스토리지 센터 가상머신 상태 변경",
    message: "스토리지 센터 가상머신을 '정지' 하시겠습니까?",
    confirmLabel: "정지",
  },
  delete: {
    title: "스토리지 센터 가상머신 상태 변경",
    message: "스토리지 센터 가상머신을 '삭제' 하시겠습니까?",
    confirmLabel: "삭제",
  },
};

interface StorageVmStatusProps {
  pollingEnabled?: boolean;
  readOnly?: boolean;
  onDeploy?: (restoreUnavailable: boolean) => void;
}

export default function StorageVmStatus({ pollingEnabled = true, readOnly = false, onDeploy }: StorageVmStatusProps) {
  const [isOpen, setIsOpen] = React.useState(false);
  const [isDeployChoiceOpen, setIsDeployChoiceOpen] = React.useState(false);
  const [confirmAction, setConfirmAction] = React.useState<StorageVmAction | null>(null);
  const [isResourceUpdateModalOpen, setIsResourceUpdateModalOpen] = React.useState(false);
  const [actionProgress, setActionProgress] = React.useState<{
    isOpen: boolean;
    title: string;
    phase: ActionProgressPhase;
    message: string;
  }>({ isOpen: false, title: "", phase: "running", message: "" });

  const handleStatusError = React.useCallback((error: unknown) => {
    console.error("storage vm status API error:", error);
  }, []);
  const { data, isCollecting, refresh } = useStatusPolling({
    fetcher: fetchStorageVmStatus,
    fallback: STORAGE_VM_STATUS_FALLBACK,
    enabled: pollingEnabled,
    onError: handleStatusError,
  });

  const isVmMissing = data.vmStatus === "not deployed";
  const isVmKnown = isVmMissing || data.vmStatus === "running" || data.vmStatus === "shutOff";
  const statusMeta = isVmMissing && !isCollecting ? { label: "미배포", color: "orange" } : vmStatusMeta(data.vmStatus, isCollecting);
  const footerMessage = isCollecting
    ? "스토리지센터 가상머신 상태를 확인하고 있습니다."
    : isVmMissing
      ? "스토리지센터 가상머신이 배포되지 않았습니다."
      : isVmKnown
        ? "스토리지센터 가상머신이 배포되었습니다."
        : "스토리지센터 가상머신 상태 정보를 확인할 수 없습니다.";
  const footerColor = `var(--pf-t--global--text--color--status--${isCollecting || !isVmKnown || isVmMissing ? 'warning' : 'success'}--default)`;
  const isVmRunning = data.vmStatus === "running";
  const isVmStopped = data.vmStatus === "shutOff";
  const currentConfirmAction = confirmAction ? STORAGE_VM_ACTIONS[confirmAction] : null;

  const onSelect = () => setIsOpen(false);

  const openConfirmActionModal = (action: StorageVmAction) => {
    setConfirmAction(action);
    setIsOpen(false);
  };

  const closeConfirmActionModal = () => {
    setConfirmAction(null);
  };

  const runAction = async (title: string, action: () => Promise<unknown>, successMessage = `${title}이 완료되었습니다.`) => {
    setActionProgress({ isOpen: true, title, phase: "running", message: `${title} 작업을 실행하고 있습니다.` });
    try {
      const result = await action();
      if (result === "no-backup") {
        setActionProgress((current) => ({ ...current, isOpen: false }));
        onDeploy?.(true);
        return;
      }
      await refresh();
      setActionProgress({ isOpen: true, title, phase: "success", message: successMessage });
    } catch (error) {
      setActionProgress({
        isOpen: true,
        title,
        phase: "error",
        message: error instanceof Error ? error.message : `${title}에 실패했습니다.`,
      });
    }
  };

  const confirmStorageVmAction = () => {
    if (!confirmAction) return;
    const action = confirmAction;
    const title = `스토리지센터VM ${STORAGE_VM_ACTIONS[action].confirmLabel}`;
    setConfirmAction(null);
    const successMessage = action === "delete" ? "스토리지센터 VM이 삭제되었습니다." : undefined;
    void runAction(title, () => controlStorageVm(action), successMessage);
  };

  const openDeploy = () => {
    setIsOpen(false);
    setIsDeployChoiceOpen(true);
  };

  const restoreVm = () => {
    setIsDeployChoiceOpen(false);
    void runAction("스토리지센터VM 복구", restoreStorageVm, "스토리지센터 VM이 복구되었습니다.");
  };

  const deployNewVm = () => {
    setIsDeployChoiceOpen(false);
    onDeploy?.(false);
  };

  const openResourceUpdateModal = () => {
    setIsResourceUpdateModalOpen(true);
    setIsOpen(false);
  };

  const closeResourceUpdateModal = () => {
    setIsResourceUpdateModalOpen(false);
  };

  const confirmResourceUpdate = (cpu: string, memory: string) => {
    setIsResourceUpdateModalOpen(false);
    void runAction(
      "스토리지센터VM 자원변경",
      () => updateStorageVmResources(cpu, memory)
    );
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
                <DropdownGroup label="VM 제어" className="ct-status-card__menu-group">
                  <DropdownItem
                    isDisabled={!isVmStopped}
                    onClick={() => openConfirmActionModal("start")}
                  >
                    스토리지센터VM 시작
                  </DropdownItem>
                  <DropdownItem
                    isDisabled={!isVmRunning}
                    onClick={() => openConfirmActionModal("stop")}
                  >
                    스토리지센터VM 정지
                  </DropdownItem>
                </DropdownGroup>
                <DropdownGroup label="관리" className="ct-status-card__menu-group">
                  <DropdownItem
                    isDisabled={!isVmStopped}
                    onClick={openResourceUpdateModal}
                  >
                    스토리지센터VM 자원변경
                  </DropdownItem>
                </DropdownGroup>
                <DropdownGroup label="VM 관리" className="ct-status-card__menu-group">
                  {isVmMissing && onDeploy && (
                    <DropdownItem onClick={openDeploy}>스토리지센터VM 배포</DropdownItem>
                  )}
                  <DropdownItem
                    isDisabled={!isVmStopped}
                    onClick={() => openConfirmActionModal("delete")}
                  >
                    스토리지센터VM 삭제
                  </DropdownItem>
                </DropdownGroup>
              </DropdownList>
            </Dropdown>
          ),
        }}
      >
        <CardTitle>
          <StatusCardHeading
            icon={<span className="ct-status-card__emoji" aria-hidden="true">🖥</span>}
            title="스토리지센터 가상머신 상태"
            subtitle="Storage Center VM"
            tone="storage-vm"
          />
        </CardTitle>
      </CardHeader>

      <CardBody>
        <InfoGrid>
          <InfoItem label="가상머신 상태" full>
            <DotStatus tone={statusMeta.color}>
              {statusMeta.label}
            </DotStatus>
          </InfoItem>
          <InfoItem label="CPU">{data.cpu}</InfoItem>
          <InfoItem label="Memory">{data.memory}</InfoItem>
        </InfoGrid>

        <UsageProgress
          label="ROOT Disk 사용량"
          value={compactDiskUsage(data.rootDiskSize)}
        />

        <CardDivider />

        <NicGroup
          title={`관리 NIC - ${nicName(data.manageNicType) || "N/A"}`}
          items={[
            { label: "IP", value: stripStatusLabel(data.manageNicIp, "IP") },
            { label: "PREFIX", value: stripStatusLabel(data.manageNicPrefix, "PREFIX") },
            { label: "GW", value: stripStatusLabel(data.manageNicGw, "GW") },
            { label: "DNS", value: stripStatusLabel(data.manageNicDns, "DNS") },
          ]}
        />

        <NicGroup
          title={`스토리지 NIC - ${[
            nicName(data.storageServerNicType),
            nicName(data.storageReplicationNicType),
          ].filter(Boolean).join(" / ") || "N/A"}`}
          items={[
            {
              label: "IP (Storage)",
              value: statusIpWithPrefix(data.storageServerNicIp, ""),
            },
            {
              label: "IP (Repl.)",
              value: statusIpWithPrefix(data.storageReplicationNicIp, ""),
            },
          ]}
        />
      </CardBody>

      <CardFooter className="ct-status-card__footer" style={{ color: footerColor }}>
        {isCollecting ? (
          <StatusLoadingMessage>{footerMessage}</StatusLoadingMessage>
        ) : footerMessage}
      </CardFooter>

      {currentConfirmAction && (
        <ConfirmActionModal
          isOpen={confirmAction !== null}
          title={currentConfirmAction.title}
          message={currentConfirmAction.message}
          {...(currentConfirmAction.confirmLabel ? { confirmLabel: currentConfirmAction.confirmLabel } : {})}
          onClose={closeConfirmActionModal}
          onConfirm={confirmStorageVmAction}
        />
      )}

      <Modal
        isOpen={isDeployChoiceOpen}
        onClose={() => setIsDeployChoiceOpen(false)}
        variant="small"
        aria-label="스토리지센터VM 배포 방식 선택"
      >
        <ModalHeader title="스토리지센터VM 배포 방식 선택" />
        <ModalBody>
          <Content>
            <p><strong>기존 VM 복구</strong>는 저장된 VM 설정과 시스템 디스크를 사용합니다.</p>
            <p><strong>새 VM 배포</strong>는 기본 이미지로 현재 호스트에 새 스토리지센터 VM을 배포합니다. 데이터 디스크는 연결하지 않습니다.</p>
            <p>{data.restoreAvailable
              ? "복구에 필요한 파일이 없으면 새 VM 배포 마법사가 열립니다."
              : "현재 복구에 필요한 파일을 찾을 수 없습니다. 기존 VM 복구를 선택하면 다시 확인한 뒤 새 VM 배포 마법사가 열립니다."}</p>
          </Content>
        </ModalBody>
        <ModalFooter>
          <Button onClick={restoreVm} isDisabled={!isVmMissing}>기존 VM 복구</Button>
          <Button variant="secondary" onClick={deployNewVm} isDisabled={!isVmMissing}>새 VM 배포</Button>
          <Button variant="link" onClick={() => setIsDeployChoiceOpen(false)}>취소</Button>
        </ModalFooter>
      </Modal>

      <VmResourceUpdateModal
        isOpen={isResourceUpdateModalOpen}
        title="스토리지센터 가상머신 자원변경"
        onClose={closeResourceUpdateModal}
        onConfirm={confirmResourceUpdate}
      />

      <ActionProgressModal
        isOpen={actionProgress.isOpen}
        title={actionProgress.title}
        phase={actionProgress.phase}
        message={actionProgress.message}
        onClose={() => setActionProgress((current) => ({ ...current, isOpen: false }))}
      />
    </Card>
  );
}
