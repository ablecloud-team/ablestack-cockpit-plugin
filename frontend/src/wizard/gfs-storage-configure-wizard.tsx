import React from "react";
import TaskProgress from "../components/common/TaskProgress";
import {
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
  Wizard,
  WizardStep,
  Title,
  Content,
  Form,
  FormGroup,
  Radio,
  TextInput,
  Button,
  Checkbox,
  Alert,
  Label,
  Spinner,
  DescriptionList,
  DescriptionListGroup,
  DescriptionListTerm,
  DescriptionListDescription,
} from "@patternfly/react-core";
import { InfoCircleIcon, AngleRightIcon } from "@patternfly/react-icons";

import ValidationErrorModal from "../components/common/ValidationErrorModal";
import StorageDiskPreparation from "../components/common/StorageDiskPreparation";
import WizardStepStatusLabel, { wizardStatusRowClass } from "../components/common/WizardStepStatus";
import { useUiFeatures } from "../hooks/useUiFeatures";
import { fetchClusterConfigProfile } from "../services/api/cluster-config";
import {
  addHciGfsStorage,
  configureGfsStonith,
  createGfsStorage,
  initGfsPcsCluster,
  setGfsPcsAlert,
  type GfsManageStonithDevice,
} from "../services/api/gfs-manage";
import { fetchDiskInventory, type DiskInventoryOption } from "../services/api/inventory";
import { markGfsConfigureComplete } from "../services/api/system-config";
import {
  formatMultipathSyncAction,
  formatMultipathSyncCompletedMessage,
  formatMultipathSyncProgressMessage,
  MultipathSyncError,
  runMultipathSync,
  type MultipathSyncAction,
  type MultipathSyncTargetResult,
} from "../services/api/multipath-sync";
import "./gfs-storage-configure-wizard.scss";
import { isIpv4 } from "./validation";

type DeployPhase = "idle" | "running" | "done" | "error";
type ExternalSyncPhase = "idle" | "running" | "success" | "error" | "skipped";
type IpmiMode = "common" | "individual";
type InventoryLoadState = "idle" | "loading" | "success" | "error";
type DeployStepId = "pcs" | "stonith" | "gfs" | "alert" | "profile";
type DeployStepStatus = "pending" | "running" | "succeeded" | "failed";

const EXTERNAL_STORAGE_PATHS: Record<MultipathSyncAction, string> = {
  sync: "다중 경로 (Multipath)",
  rescan: "단일 경로",
};

const EXTERNAL_SYNC_STATUS = {
  idle: { status: "pending", label: "대기" },
  running: { status: "running", label: "진행 중" },
  success: { status: "succeeded", label: "완료" },
  error: { status: "failed", label: "실패" },
  skipped: { status: "skipped", label: "건너뜀" },
} as const;

interface MonitoringHostIpmi {
  hostName: string;
  ip: string;
  username: string;
  password: string;
}

interface GfsStorageConfigureWizardModalProps {
  diskInventoryAction?: 'gfs' | 'rbd' | 'external-gfs';
  isOpen: boolean;
  onClose: () => void;
  onCompleted?: () => void;
}

export default function GfsStorageConfigureWizardModal({
  diskInventoryAction = 'gfs',
  isOpen,
  onClose,
  onCompleted,
}: GfsStorageConfigureWizardModalProps) {
  const hciAddon = diskInventoryAction === "external-gfs";
  const [selectedExternalSyncAction, setExternalSyncAction] = React.useState<MultipathSyncAction>("sync");
  const [selectedDisks, setSelectedDisks] = React.useState<string[]>([]);
  const [ipmiMode, setIpmiMode] = React.useState<IpmiMode>("common");
  const [ipmiCommonUser, setIpmiCommonUser] = React.useState("");
  const [ipmiCommonPass, setIpmiCommonPass] = React.useState("");
  const [ipmiHosts, setIpmiHosts] = React.useState<MonitoringHostIpmi[]>([]);
  const [diskOptions, setDiskOptions] = React.useState<DiskInventoryOption[]>([]);
  const [diskLoadState, setDiskLoadState] = React.useState<InventoryLoadState>("idle");
  const [diskLoadError, setDiskLoadError] = React.useState("");
  const [diskPreparationOpen, setDiskPreparationOpen] = React.useState(false);
  const [clusterLoadState, setClusterLoadState] = React.useState<InventoryLoadState>("idle");
  const [clusterLoadError, setClusterLoadError] = React.useState("");
  const [isVmCluster, setIsVmCluster] = React.useState(false);
  const { vmStorageSinglePath } = useUiFeatures(isOpen && diskInventoryAction === "gfs");
  const isVmStorage = diskInventoryAction === "gfs" && (clusterLoadState !== "success" || isVmCluster);
  const allowSinglePath = !isVmStorage || vmStorageSinglePath;
  const externalSyncAction = allowSinglePath ? selectedExternalSyncAction : "sync";
  const gfsDiskOptions = allowSinglePath ? diskOptions : diskOptions.filter((disk) =>
    disk.type === "mpath" || disk.pathMode.toLowerCase() === "multipath" ||
    disk.deviceId.startsWith("/dev/disk/by-id/dm-uuid-mpath-")
  );

  const [reviewOpen, setReviewOpen] = React.useState({
    external: true,
    disk: true,
    ipmi: true,
  });
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [cancelConfirmOpen, setCancelConfirmOpen] = React.useState(false);
  const [validationMessage, setValidationMessage] = React.useState("");
  const [externalSyncPhase, setExternalSyncPhase] = React.useState<ExternalSyncPhase>("idle");
  const [externalSyncMessage, setExternalSyncMessage] = React.useState("");
  const [externalSyncResults, setExternalSyncResults] = React.useState<MultipathSyncTargetResult[]>([]);
  const [deployPhase, setDeployPhase] = React.useState<DeployPhase>("idle");
  const [deployMessage, setDeployMessage] = React.useState("");
  const [mountPoint, setMountPoint] = React.useState("");
  const [deploySteps, setDeploySteps] = React.useState<Record<DeployStepId, DeployStepStatus>>({
    pcs: "pending",
    stonith: "pending",
    gfs: "pending",
    alert: "pending",
    profile: "pending",
  });
  const [disableNav, setDisableNav] = React.useState(false);

  const nextStepRef = React.useRef<null | (() => void)>(null);

  const resetState = React.useCallback(() => {
    setExternalSyncAction("sync");
    setSelectedDisks([]);
    setIpmiMode("common");
    setIpmiCommonUser("");
    setIpmiCommonPass("");
    setIpmiHosts([]);
    setDiskOptions([]);
    setDiskLoadState("idle");
    setDiskLoadError("");
    setDiskPreparationOpen(false);
    setClusterLoadState("idle");
    setClusterLoadError("");
    setReviewOpen({ external: true, disk: true, ipmi: true });
    setConfirmOpen(false);
    setCancelConfirmOpen(false);
    setValidationMessage("");
    setExternalSyncPhase("idle");
    setExternalSyncMessage("");
    setExternalSyncResults([]);
    setDeployPhase("idle");
    setDeployMessage("");
    setMountPoint("");
    setDeploySteps({ pcs: "pending", stonith: "pending", gfs: "pending", alert: "pending", profile: "pending" });
    setDisableNav(false);
  }, []);

  const handleClose = () => {
    onClose();
    resetState();
  };

  const requestClose = () => {
    if (diskPreparationOpen) return;
    if (hciAddon && deployPhase === "running") return;
    if (deployPhase === "done") {
      handleClose();
      return;
    }
    setCancelConfirmOpen(true);
  };

  const closeDiskPreparation = () => setDiskPreparationOpen(false);

  React.useEffect(() => {
    if (!isOpen) return;

    let isActive = true;

    setDiskLoadState("loading");
    setDiskLoadError("");
    fetchDiskInventory(diskInventoryAction)
      .then((options) => {
        console.log("disk options:", options);
        if (!isActive) return;
        setDiskOptions(options);
        setSelectedDisks((prev) => prev.filter((diskId) => (
          options.some((disk) => disk.value === diskId && !disk.inUse)
        )));
        setDiskLoadState("success");
      })
      .catch((error) => {
        if (!isActive) return;
        setDiskOptions([]);
        setSelectedDisks([]);
        setDiskLoadState("error");
        setDiskLoadError(error instanceof Error ? error.message : "GFS 디스크 목록을 불러오지 못했습니다.");
      });

    setClusterLoadState("loading");
    setClusterLoadError("");
    fetchClusterConfigProfile()
      .then((profile) => {
        if (!isActive) return;

        setIsVmCluster(profile.type === "ablestack-vm");
        const hosts = profile.hosts
          .map((host, index) => ({
            hostName: host.hostname || `host-${host.index || index + 1}`,
            ip: "",
            username: "",
            password: "",
          }))
          .filter((host) => host.hostName);

        setIpmiHosts((prev) => hosts.map((host) => {
          const existing = prev.find((item) => item.hostName === host.hostName);
          return existing ? { ...host, ...existing, hostName: host.hostName } : host;
        }));
        setClusterLoadState("success");
      })
      .catch((error) => {
        if (!isActive) return;
        setIpmiHosts([]);
        setClusterLoadState("error");
        setClusterLoadError(error instanceof Error ? error.message : "cluster.json 정보를 불러오지 못했습니다.");
      });

    return () => {
      isActive = false;
    };
  }, [isOpen, diskInventoryAction]);

  const isExternalSyncRunning = externalSyncPhase === "running";
  const canContinueExternalSync = externalSyncPhase === "success" || externalSyncPhase === "skipped";
  const externalSyncStatus = EXTERNAL_SYNC_STATUS[externalSyncPhase];
  const namedExternalSyncResults = externalSyncResults.filter(({ hostname, target }) =>
    !["", "local", "localhost"].includes((hostname || target).toLowerCase())
  );

  const updateIpmiHost = (index: number, patch: Partial<MonitoringHostIpmi>) => {
    setIpmiHosts((prev) => prev.map((host, hostIndex) => (
      hostIndex === index ? { ...host, ...patch } : host
    )));
  };

  const validateGfsStorage = () => {
    if (!canContinueExternalSync) {
      return "외부 스토리지 작업을 실행하거나 건너뛰어 주세요.";
    }

    if (selectedDisks.length === 0) {
      return "GFS 디스크를 선택해주세요.";
    }
    if (selectedDisks.some((id) => !gfsDiskOptions.some((disk) => disk.value === id && !disk.inUse))) {
      return "사용 가능한 GFS 디스크를 다시 선택해 주세요.";
    }

    if (diskLoadState === "error") {
      return `GFS 디스크 정보를 확인해주세요. ${diskLoadError}`;
    }

    if (clusterLoadState === "error") {
      return `cluster.json 정보를 확인해주세요. ${clusterLoadError}`;
    }

    if (ipmiHosts.length === 0) {
      return "cluster.json의 호스트 정보를 확인해주세요.";
    }

    const missingIpmi = ipmiHosts.find((host) => !host.ip.trim());
    if (missingIpmi) {
      return `${missingIpmi.hostName} IPMI IP를 입력해주세요.`;
    }

    const invalidIpmi = ipmiHosts.find((host) => !isIpv4(host.ip));
    if (invalidIpmi) {
      return `${invalidIpmi.hostName} IPMI IP 형식을 확인해주세요.`;
    }

    if (ipmiMode === "common") {
      if (!ipmiCommonUser.trim()) return "IPMI 아이디를 입력해주세요.";
      if (!ipmiCommonPass.trim()) return "IPMI 비밀번호를 입력해주세요.";
      return "";
    }

    const missingCredential = ipmiHosts.find((host) => !host.username.trim() || !host.password.trim());
    if (missingCredential) {
      return `${missingCredential.hostName} IPMI 아이디와 비밀번호를 입력해주세요.`;
    }

    return "";
  };

  const resetExternalSyncExecution = (phase: "idle" | "skipped" = "idle") => {
    setExternalSyncPhase(phase);
    setExternalSyncMessage("");
    setExternalSyncResults([]);
  };

  const reloadGfsDisks = async () => {
    setDiskLoadState("loading");
    setDiskLoadError("");
    try {
      const options = await fetchDiskInventory(diskInventoryAction);
      setDiskOptions(options);
      setSelectedDisks((current) => current.filter((id) => options.some((disk) => disk.value === id && !disk.inUse)));
      setDiskLoadState("success");
    } catch (error) {
      setDiskOptions([]);
      setSelectedDisks([]);
      setDiskLoadState("error");
      setDiskLoadError(error instanceof Error ? error.message : String(error));
      throw error;
    }
  };

  const executeExternalStorageSync = async () => {
    const actionLabel = formatMultipathSyncAction(externalSyncAction);

    setExternalSyncPhase("running");
    setExternalSyncMessage(formatMultipathSyncProgressMessage(externalSyncAction));
    setExternalSyncResults([]);

    try {
      const result = await runMultipathSync(externalSyncAction, hciAddon);

      setExternalSyncResults(result.results);
      if (hciAddon || isVmStorage) await reloadGfsDisks();
      setExternalSyncPhase("success");
      setExternalSyncMessage(formatMultipathSyncCompletedMessage(externalSyncAction));
    } catch (error) {
      const result = error instanceof MultipathSyncError ? error.result : null;

      console.error("multipath sync API error:", error);
      setExternalSyncResults(result?.results ?? []);
      setExternalSyncPhase("error");
      setExternalSyncMessage(
        error instanceof Error
          ? error.message
          : `${actionLabel}에 실패했습니다.`
      );
    }
  };

  const setDeployStep = (step: DeployStepId, status: DeployStepStatus) => {
    setDeploySteps((prev) => ({ ...prev, [step]: status }));
  };

  const stonithDevices = (): GfsManageStonithDevice[] => ipmiHosts.map((host) => ({
    ipaddr: host.ip.trim(),
    ipport: "623",
    login: ipmiMode === "common" ? ipmiCommonUser.trim() : host.username.trim(),
    passwd: ipmiMode === "common" ? ipmiCommonPass : host.password,
    hostname: host.hostName,
  }));

  const executeDeploy = async () => {
    setDeployMessage(hciAddon ? "기존 Pacemaker에 외부 GFS2 스토리지를 추가하고 있습니다."
      : isVmCluster ? "Pacemaker 클러스터를 준비하고 있습니다." : "GFS PCS 초기화를 시작하고 있습니다.");
    setDeploySteps({ pcs: "running", stonith: "pending", gfs: "pending", alert: "pending", profile: "pending" });

    try {
      if (hciAddon) {
        const result = await addHciGfsStorage(selectedDisks, stonithDevices());
        const storage = result.val as { mount_point?: string } | undefined;
        setMountPoint(storage?.mount_point ?? "");
        setDeployPhase("done");
        setDisableNav(false);
        setDeployMessage("외부 GFS2 스토리지를 모든 호스트에 마운트했습니다.");
        onCompleted?.();
        return;
      }
      await initGfsPcsCluster(selectedDisks);
      setDeployStep("pcs", "succeeded");
      setDeployStep("stonith", "running");
      setDeployMessage(isVmCluster ? "호스트별 IPMI 펜싱을 구성하고 상태를 확인하고 있습니다." : "IPMI STONITH 구성을 적용하고 있습니다.");

      await configureGfsStonith(stonithDevices());
      setDeployStep("stonith", "succeeded");
      setDeployStep("gfs", "running");
      setDeployMessage("PCS locking 안정화를 확인하고 GFS2 리소스를 생성하고 있습니다.");

      await createGfsStorage(selectedDisks);
      setDeployStep("gfs", "succeeded");
      setDeployStep("alert", "running");
      setDeployMessage("PCS 알림 구성을 적용하고 있습니다.");

      await setGfsPcsAlert();
      setDeployStep("alert", "succeeded");
      setDeployStep("profile", "running");
      setDeployMessage("전체 호스트의 GFS 구성 완료 상태를 반영하고 있습니다.");

      await markGfsConfigureComplete();
      setDeployStep("profile", "succeeded");
      setDeployPhase("done");
      setDisableNav(false);
      setDeployMessage("PCS 클러스터와 IPMI STONITH 및 GFS 디스크 구성이 완료되었습니다.");
      onCompleted?.();
    } catch (error) {
      setDeployPhase("error");
      setDisableNav(false);
      setDeployMessage(error instanceof Error ? error.message : "GFS 구성 작업 실행에 실패했습니다.");
      setDeploySteps((prev) => {
        const next = { ...prev };
        (Object.keys(next) as DeployStepId[]).forEach((step) => {
          if (next[step] === "running") {
            next[step] = "failed";
          }
        });
        return next;
      });
    }
  };

  const startDeploy = () => {
    const message = validateGfsStorage();
    if (message) {
      setValidationMessage(message);
      setConfirmOpen(false);
      return;
    }

    setValidationMessage("");
    setConfirmOpen(false);
    setDeployPhase("running");
    setDisableNav(true);
    setDeployMessage("");
    setDeploySteps({ pcs: "pending", stonith: "pending", gfs: "pending", alert: "pending", profile: "pending" });
    nextStepRef.current?.();
    void executeDeploy();
  };

  const diskLabel = (diskId: string) => gfsDiskOptions.find((disk) => disk.value === diskId)?.label || diskId;
  const wizardFooter = (
    activeStep: any,
    goToNextStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>,
    goToPrevStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>
  ) => {
    if (!activeStep) return null;
    const stepId = String(activeStep.id);
    const isFirst = stepId === "gfs-overview";
    const isReview = stepId === "gfs-review";
    const isDeploy = stepId === "gfs-deploy";
    const isFinish = stepId === "gfs-finish";
    const isExternalSync = stepId === "gfs-external-storage-sync";
    const isExternalSyncRequired = isExternalSync && !canContinueExternalSync;

    if (isReview) {
      nextStepRef.current = goToNextStep;
    }

    const handlePrimary = () => {
      if (isReview) {
        setConfirmOpen(true);
        return;
      }
      if (isDeploy) {
        if (deployPhase === "error") {
          setConfirmOpen(true);
          return;
        }
        if (deployPhase !== "done") {
          return;
        }
        goToNextStep();
        return;
      }
      if (isFinish) {
        handleClose();
        return;
      }
      goToNextStep();
    };

    const primaryLabel = isReview
      ? "구성"
      : isDeploy
        ? deployPhase === "done"
          ? "완료"
          : deployPhase === "error"
            ? "다시 구성"
            : "구성 중"
      : isFinish
        ? "닫기"
        : "다음";
    const primaryDisabled = diskPreparationOpen || isExternalSyncRequired ||
      isExternalSyncRunning ||
      (isDeploy && deployPhase !== "done" && deployPhase !== "error");

    return (
      <div className="ct-gfs-storage-wizard__footer">
        <Button variant="primary" onClick={handlePrimary} isDisabled={primaryDisabled}>
          {primaryLabel}
        </Button>
        {!isFirst && !isDeploy && !isFinish && (
          <Button variant="secondary" isDisabled={diskPreparationOpen} onClick={goToPrevStep}>
            이전
          </Button>
        )}
        {!isDeploy && !isFinish && (
          <Button variant="link" isDisabled={diskPreparationOpen} onClick={requestClose}>
            취소
          </Button>
        )}
      </div>
    );
  };

  return (
    <>
      <Modal
        isOpen={isOpen}
        // onClose={handleClose}
        variant="large"
        aria-label={hciAddon ? "외부 GFS2 스토리지 추가 마법사" : "GFS 스토리지 구성 마법사"}
        className="ct-gfs-storage-wizard__modal"
      >
        <Wizard
          onClose={requestClose}
          onSave={handleClose}
          width="100%"
          navAriaLabel="GFS 스토리지 구성 단계"
          isVisitRequired
          className={[
            "ct-gfs-storage-wizard",
            disableNav || diskPreparationOpen ? "ct-gfs-storage-wizard--nav-locked" : "",
            deployPhase !== "idle" ? "ct-wizard--execution-visible" : "",
            deployPhase === "done" ? "ct-wizard--complete-visible" : "",
          ].join(" ")}
          footer={wizardFooter}
          onStepChange={(_event, currentStep) => {
            const stepId = String(currentStep.id);
            if (stepId === "gfs-deploy") {
              setDisableNav(true);
              return;
            }
            setDisableNav(false);
          }}
          header={
            <div className="ct-gfs-storage-wizard__header">
              <div>
                <Title headingLevel="h1" size="2xl" className="ct-gfs-storage-wizard__title">
                  {hciAddon ? "외부 GFS2 스토리지 추가 마법사" : "GFS 스토리지 구성 마법사"}
                </Title>
                <Content className="ct-gfs-storage-wizard__subtitle">
                  <Content component="p">
                    GFS 스토리지를 모든 호스트에 구성하기 위해, 스토리지 배포를 단계별로 체계적으로 진행합니다.
                  </Content>
                </Content>
              </div>
              <button
                type="button"
                className="ct-gfs-storage-wizard__close"
                aria-label="Close"
                onClick={requestClose}
              >
                ×
              </button>
            </div>
          }
        >
          <WizardStep name="개요" id="gfs-overview">
            <div className="ct-gfs-storage-wizard__content">
              <Content>
                {hciAddon && <Content component="p">기존 HCI 호스트 클러스터에 공유 LUN을 GFS2로 추가합니다.</Content>}
                <Content component="p">
                  GFS 스토리지 구성 마법사는 클러스터 환경에서 GFS 스토리지를 모든 호스트에 일관되게 구성하고, 운영에 필요한
                  설정을 자동으로 적용하는 도구입니다. GFS 스토리지를 배포하기 위해서는 다음의 정보가 필요합니다.
                </Content>
                <Content component="ul">
                  <Content component="li">SAN 스토리지에서 클러스터 환경의 디스크 할당 및 WWN 정보</Content>
                  <Content component="li">클러스터 환경의 GFS 스토리지 디스크 연결</Content>
                  <Content component="li">호스트별 원격 관리(IPMI) 정보</Content>
                </Content>
                <Content component="p">
                  필요한 정보를 먼저 준비하십시오. 정보가 준비되었다면 "다음" 버튼을 눌러 GFS 스토리지 구성을 시작합니다.
                </Content>
              </Content>
            </div>
          </WizardStep>

          <WizardStep name="외부 스토리지 확인" id="gfs-external-storage-sync">
            <div className="ct-gfs-storage-wizard__content">
              <Content component="p">
                {allowSinglePath
                  ? "모든 클러스터 호스트에 공유 LUN을 연결한 뒤, 스토리지 연결 방식에 맞는 작업을 실행해 주세요."
                  : "모든 클러스터 호스트에 공유 LUN을 다중 경로로 연결한 뒤, 외부 스토리지 동기화를 실행해 주세요."}
              </Content>
              <Form className="ct-gfs-storage-wizard__section ct-gfs-storage-wizard__form-horizontal" isHorizontal>
                {allowSinglePath ? (
                  <FormGroup label="외부 스토리지 연결 방식" role="radiogroup" isRequired fieldId="gfs-external-sync-mode">
                    <div>
                      <div className="ct-gfs-storage-wizard__choice-grid ct-gfs-storage-wizard__choice-grid--two">
                        {(["sync", "rescan"] as const).map((action) => (
                          <Radio
                            key={action}
                            id={`gfs-external-${action}`}
                            name="gfs-external-sync"
                            label={EXTERNAL_STORAGE_PATHS[action]}
                            isChecked={externalSyncAction === action}
                            isDisabled={isExternalSyncRunning}
                            onChange={() => {
                              setExternalSyncAction(action);
                              resetExternalSyncExecution();
                            }}
                          />
                        ))}
                      </div>
                      <div className="ct-gfs-storage-wizard__helper-text">
                        다중 경로는 멀티패스 구성을 동기화하고, 단일 경로는 연결된 디스크를 다시 검색합니다.
                      </div>
                    </div>
                  </FormGroup>
                ) : (
                  <FormGroup label="외부 스토리지 연결 방식" fieldId="gfs-external-sync-mode">
                    <span id="gfs-external-sync-mode">{EXTERNAL_STORAGE_PATHS.sync}</span>
                  </FormGroup>
                )}
                <FormGroup label="외부 스토리지 작업" role="group" fieldId="gfs-external-sync-action">
                  <div className="ct-gfs-storage-wizard__external-sync-action">
                    <Button
                      variant="secondary"
                      isDisabled={isExternalSyncRunning}
                      onClick={() => void executeExternalStorageSync()}
                    >
                      {isExternalSyncRunning
                        ? "실행 중"
                        : `${formatMultipathSyncAction(externalSyncAction)} 실행`}
                    </Button>
                    <Button
                      variant="link"
                      isDisabled={isExternalSyncRunning || canContinueExternalSync}
                      onClick={() => resetExternalSyncExecution("skipped")}
                    >
                      건너뛰기
                    </Button>
                    <div className="ct-gfs-storage-wizard__external-sync-status" aria-live="polite">
                      <WizardStepStatusLabel
                        status={externalSyncStatus.status}
                        ariaLabel="외부 스토리지 작업 진행 중"
                      />
                    </div>
                  </div>
                  <div className="ct-gfs-storage-wizard__helper-text">
                    {allowSinglePath
                      ? "필요한 디스크가 이미 검색되어 있으면 건너뛸 수 있습니다."
                      : "공유 LUN이 모든 호스트에서 멀티패스 장치로 인식되어 있으면 건너뛸 수 있습니다."}
                  </div>
                  {externalSyncMessage && (
                    <Alert
                      isInline
                      variant={externalSyncPhase === "error" ? "danger" : externalSyncPhase === "success" ? "success" : "info"}
                      title={externalSyncMessage}
                      className="ct-gfs-storage-wizard__sync-message"
                    />
                  )}
                  {namedExternalSyncResults.length > 0 && (
                    <div className="ct-gfs-storage-wizard__sync-result">
                      {namedExternalSyncResults.map((target, index) => (
                        <div
                          key={`${target.hostname || target.target}-${index}`}
                          className="ct-gfs-storage-wizard__sync-target"
                        >
                          <div className="ct-gfs-storage-wizard__sync-target-main">
                            <strong>{target.hostname || target.target}</strong>
                            <Label color={target.code === 200 ? "green" : "red"}>
                              {target.code === 200 ? "성공" : "실패"}
                            </Label>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </FormGroup>
              </Form>
            </div>
          </WizardStep>

          <WizardStep
            name="GFS 디스크 구성"
            id="gfs-disk-configure"
            isDisabled={!canContinueExternalSync}
          >
            <div className="ct-gfs-storage-wizard__content">
              <Content component="p">
                {allowSinglePath
                  ? "클러스터에 연결된 iSCSI 또는 FC 디스크 중 GFS에 사용할 디스크를 선택해 주세요."
                  : "멀티패스 장치로 인식된 공유 LUN 중 GFS에 사용할 디스크를 선택해 주세요."}
              </Content>
              <Form className="ct-gfs-storage-wizard__section ct-gfs-storage-wizard__form-horizontal" isHorizontal>
                <FormGroup label="GFS용 디스크 구성 대상 장치" isRequired fieldId="gfs-disk-list">
                  {diskLoadState === "loading" ? (
                    <div className="ct-gfs-storage-wizard__loading">
                      <Spinner size="sm" aria-label="GFS 디스크 목록 확인 중" />
                      <span>GFS 디스크 목록을 불러오는 중입니다.</span>
                    </div>
                  ) : diskLoadState === "error" ? (
                    <Alert
                      isInline
                      variant="danger"
                      title="GFS 디스크 목록을 불러오지 못했습니다."
                      className="ct-gfs-storage-wizard__inline-alert"
                      actionLinks={
                        <Button variant="link" onClick={() => void reloadGfsDisks().catch(() => undefined)}>
                          디스크 목록 다시 조회
                        </Button>
                      }
                    >
                      {diskLoadError}
                    </Alert>
                  ) : gfsDiskOptions.length === 0 ? (
                    <Alert
                      isInline
                      variant="warning"
                      title="GFS 디스크 후보가 없습니다."
                      className="ct-gfs-storage-wizard__inline-alert"
                    >
                      {allowSinglePath
                        ? "디스크 할당을 확인하고, 이전 단계에서 연결 방식에 맞는 작업을 실행해 주세요."
                        : "공유 LUN의 다중 경로 연결을 확인하고, 이전 단계에서 외부 스토리지 동기화를 실행해 주세요."}
                    </Alert>
                  ) : (
                    <div className="ct-gfs-storage-wizard__disk-list" role="table" aria-label="GFS 디스크 목록">
                      <div className="ct-gfs-storage-wizard__disk-row ct-gfs-storage-wizard__disk-row--head" role="row">
                        <span role="columnheader">선택</span>
                        <span role="columnheader">디스크 이름</span>
                        <span role="columnheader">UUID</span>
                        <span role="columnheader">사이즈</span>
                        <span role="columnheader">상태</span>
                      </div>
                      {gfsDiskOptions.map((disk) => (
                        <label
                          key={disk.value}
                          className={`ct-gfs-storage-wizard__disk-row${disk.inUse ? " ct-disk-table__row--disabled" : ""}`}
                          role="row"
                        >
                          <span role="cell">
                            <Checkbox
                              id={`gfs-disk-${disk.value.replace(/[^a-zA-Z0-9_-]/g, "-")}`}
                              aria-label={`${disk.name || disk.value} 선택`}
                              isChecked={selectedDisks.includes(disk.value)}
                              isDisabled={disk.inUse || diskPreparationOpen}
                              onChange={(_event, checked) => {
                                setSelectedDisks((prev) =>
                                  checked ? [...prev, disk.value] : prev.filter((item) => item !== disk.value)
                                );
                              }}
                            />
                          </span>
                          <strong role="cell">{disk.device || "-"}</strong>
                          <span role="cell">{disk.uuid || "-"}</span>
                          <span role="cell">{disk.size || "-"}</span>
                          <span role="cell">
                            {disk.inUse ? disk.inUseReason || "사용 중" : disk.state || "사용 가능"}
                          </span>
                        </label>
                      ))}
                    </div>
                  )}
                </FormGroup>
              </Form>
              {(hciAddon || isVmCluster) && (
                <div className="ct-gfs-storage-wizard__disk-preparation">
                  <Button variant="secondary" aria-haspopup="dialog" onClick={() => setDiskPreparationOpen(true)}>
                    GFS 디스크 초기화
                  </Button>
                </div>
              )}
              <Alert
                isInline
                title="GFS용 디스크 자원 구성 시 참고사항"
                variant="info"
                customIcon={<InfoCircleIcon />}
                className="ct-gfs-storage-wizard__info"
              >
                <Content component="p">
                  GFS 파일 시스템은 Linux 커널 파일 시스템 인터페이스(VFS 레이어)와 직접 연결 시키는 원시적 파일 시스템입니다.
                </Content>
                <Content component="p">
                  사용할 GFS용 디스크가 알맞는지 종류, 사이즈 및 경로(WWN)를 잘 확인하시기 바랍니다.
                </Content>
              </Alert>
            </div>
          </WizardStep>

          <WizardStep
            name="IPMI 정보"
            id="gfs-ipmi"
            isDisabled={!canContinueExternalSync}
          >
            <div className="ct-gfs-storage-wizard__content">
              <Content component="p">
                클러스터를 구성하기 위한 각 호스트의 IPMI 정보를 설정합니다. 아래의 항목에 값을 입력하십시오.
              </Content>
              {clusterLoadState === "loading" && (
                <div className="ct-gfs-storage-wizard__loading">
                  <Spinner size="sm" aria-label="클러스터 호스트 정보 확인 중" />
                  <span>cluster.json의 호스트 정보를 불러오는 중입니다.</span>
                </div>
              )}
              {clusterLoadState === "error" && (
                <Alert
                  isInline
                  variant="danger"
                  title="cluster.json 호스트 정보를 불러오지 못했습니다."
                  className="ct-gfs-storage-wizard__inline-alert"
                >
                  {clusterLoadError}
                </Alert>
              )}
              <Form className="ct-gfs-storage-wizard__section ct-gfs-storage-wizard__form-horizontal" isHorizontal>
                <FormGroup label="IPMI 구성 준비" isRequired fieldId="gfs-ipmi-mode">
                  <div className="ct-gfs-storage-wizard__choice-grid ct-gfs-storage-wizard__choice-grid--two">
                    <Radio
                      id="gfs-ipmi-common"
                      name="gfs-ipmi-mode"
                      label="공통 자격 증명"
                      isChecked={ipmiMode === "common"}
                      onChange={() => setIpmiMode("common")}
                    />
                    <Radio
                      id="gfs-ipmi-individual"
                      name="gfs-ipmi-mode"
                      label="개별 자격 증명"
                      isChecked={ipmiMode === "individual"}
                      onChange={() => setIpmiMode("individual")}
                    />
                  </div>
                </FormGroup>
              </Form>

              {ipmiMode === "common" ? (
                <Form className="ct-gfs-storage-wizard__section ct-gfs-storage-wizard__form-horizontal" isHorizontal>
                  {ipmiHosts.map((host, index) => (
                    <FormGroup
                      key={`gfs-ipmi-common-${host.hostName}`}
                      label={`${host.hostName} IPMI IP`}
                      isRequired
                      fieldId={`gfs-ipmi-common-ip-${index}`}
                    >
                      <TextInput
                        id={`gfs-ipmi-common-ip-${index}`}
                        value={host.ip}
                        placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                        onChange={(_event, value) => updateIpmiHost(index, { ip: String(value) })}
                      />
                    </FormGroup>
                  ))}
                  <FormGroup label="공통 사용자" isRequired fieldId="gfs-ipmi-common-user">
                    <TextInput
                      id="gfs-ipmi-common-user"
                      value={ipmiCommonUser}
                      onChange={(_event, value) => setIpmiCommonUser(String(value))}
                    />
                  </FormGroup>
                  <FormGroup label="공통 비밀번호" isRequired fieldId="gfs-ipmi-common-pass">
                    <TextInput
                      id="gfs-ipmi-common-pass"
                      type="password"
                      value={ipmiCommonPass}
                      onChange={(_event, value) => setIpmiCommonPass(String(value))}
                    />
                  </FormGroup>
                </Form>
              ) : (
                <Form className="ct-gfs-storage-wizard__section ct-gfs-storage-wizard__ipmi-host-list">
                  {ipmiHosts.map((host, index) => (
                    <section className="ct-gfs-storage-wizard__ipmi-host" key={`gfs-ipmi-individual-${host.hostName}`}>
                      <h3 className="ct-gfs-storage-wizard__ipmi-host-title">{host.hostName}</h3>
                      <div className="ct-gfs-storage-wizard__ipmi-host-fields">
                        <FormGroup label="IPMI IP" isRequired fieldId={`gfs-ipmi-ip-${index}`}>
                          <TextInput
                            id={`gfs-ipmi-ip-${index}`}
                            value={host.ip}
                            placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                            onChange={(_event, value) => updateIpmiHost(index, { ip: String(value) })}
                          />
                        </FormGroup>
                        <FormGroup label="사용자" isRequired fieldId={`gfs-ipmi-user-${index}`}>
                          <TextInput
                            id={`gfs-ipmi-user-${index}`}
                            value={host.username}
                            placeholder="아이디를 입력하세요."
                            onChange={(_event, value) => updateIpmiHost(index, { username: String(value) })}
                          />
                        </FormGroup>
                        <FormGroup label="비밀번호" isRequired fieldId={`gfs-ipmi-pass-${index}`}>
                          <TextInput
                            id={`gfs-ipmi-pass-${index}`}
                            type="password"
                            value={host.password}
                            placeholder="비밀번호를 입력하세요."
                            onChange={(_event, value) => updateIpmiHost(index, { password: String(value) })}
                          />
                        </FormGroup>
                      </div>
                    </section>
                  ))}
                </Form>
              )}
            </div>
          </WizardStep>

          <WizardStep
            name="설정확인"
            id="gfs-review"
            isDisabled={!canContinueExternalSync}
          >
            <div className="ct-gfs-storage-wizard__content">
              <Content>
                <Content component="p">
                  GFS 스토리지 구성을 위해 입력한 설정 정보는 다음과 같습니다. 입력한 정보를 수정하고자 하는 경우, 해당 탭으로
                  이동하여 정보를 수정하십시오.
                </Content>
                <Content component="p">모든 정보를 확인한 후 "배포"를 시작합니다.</Content>
              </Content>
              <div className="ct-gfs-storage-wizard__review-accordion">
                <div className="ct-gfs-storage-wizard__review-section">
                  <button
                    type="button"
                    className="ct-gfs-storage-wizard__review-header"
                    onClick={() => setReviewOpen((prev) => ({ ...prev, external: !prev.external }))}
                  >
                    <span>외부 스토리지</span>
                    <span className={reviewOpen.external ? "ct-gfs-chevron ct-gfs-chevron--open" : "ct-gfs-chevron"}>
                      <AngleRightIcon aria-hidden="true" />
                    </span>
                  </button>
                  {reviewOpen.external && (
                    <div className="ct-gfs-storage-wizard__review-body">
                      <DescriptionList isHorizontal className="ct-gfs-storage-wizard__review-detail">
                        <DescriptionListGroup>
                          <DescriptionListTerm>연결 방식</DescriptionListTerm>
                          <DescriptionListDescription>{EXTERNAL_STORAGE_PATHS[externalSyncAction]}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>작업 상태</DescriptionListTerm>
                          <DescriptionListDescription>{externalSyncStatus.label}</DescriptionListDescription>
                        </DescriptionListGroup>
                      </DescriptionList>
                    </div>
                  )}
                </div>

                <div className="ct-gfs-storage-wizard__review-section">
                  <button
                    type="button"
                    className="ct-gfs-storage-wizard__review-header"
                    onClick={() => setReviewOpen((prev) => ({ ...prev, disk: !prev.disk }))}
                  >
                    <span>GFS 디스크 구성</span>
                    <span className={reviewOpen.disk ? "ct-gfs-chevron ct-gfs-chevron--open" : "ct-gfs-chevron"}>
                      <AngleRightIcon aria-hidden="true" />
                    </span>
                  </button>
                  {reviewOpen.disk && (
                    <div className="ct-gfs-storage-wizard__review-body">
                      <DescriptionList isHorizontal className="ct-gfs-storage-wizard__review-detail">
                        <DescriptionListGroup>
                          <DescriptionListTerm>GFS 디스크</DescriptionListTerm>
                          <DescriptionListDescription>
                            {selectedDisks.length === 0
                              ? "미선택"
                              : selectedDisks
                                  .map((diskId) => diskLabel(diskId))
                                  .join(", ")}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                      </DescriptionList>
                    </div>
                  )}
                </div>

                <div className="ct-gfs-storage-wizard__review-section">
                  <button
                    type="button"
                    className="ct-gfs-storage-wizard__review-header"
                    onClick={() => setReviewOpen((prev) => ({ ...prev, ipmi: !prev.ipmi }))}
                  >
                    <span>IPMI 정보</span>
                    <span className={reviewOpen.ipmi ? "ct-gfs-chevron ct-gfs-chevron--open" : "ct-gfs-chevron"}>
                      <AngleRightIcon aria-hidden="true" />
                    </span>
                  </button>
                  {reviewOpen.ipmi && (
                    <div className="ct-gfs-storage-wizard__review-body">
                      <DescriptionList isHorizontal className="ct-gfs-storage-wizard__review-detail">
                        <DescriptionListGroup>
                          <DescriptionListTerm>IPMI 구성</DescriptionListTerm>
                          <DescriptionListDescription>{ipmiMode === "common" ? "공통 자격 증명" : "개별 자격 증명"}</DescriptionListDescription>
                        </DescriptionListGroup>
                        {ipmiMode === "common" ? (
                          <>
                            <DescriptionListGroup>
                              <DescriptionListTerm>공통 사용자</DescriptionListTerm>
                              <DescriptionListDescription>{ipmiCommonUser || "미입력"}</DescriptionListDescription>
                            </DescriptionListGroup>
                            <DescriptionListGroup>
                              <DescriptionListTerm>공통 비밀번호</DescriptionListTerm>
                              <DescriptionListDescription>{ipmiCommonPass ? "●●●●●●" : "미입력"}</DescriptionListDescription>
                            </DescriptionListGroup>
                          </>
                        ) : null}
                        <DescriptionListGroup>
                          <DescriptionListTerm>호스트 IPMI</DescriptionListTerm>
                          <DescriptionListDescription>
                            {ipmiHosts.map((host) => (
                              <div key={`review-ipmi-${host.hostName}`}>
                                {host.hostName}: {host.ip || "미입력"}
                              </div>
                            ))}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                      </DescriptionList>
                    </div>
                  )}
                </div>
              </div>
            </div>
          </WizardStep>

          <WizardStep name="구성" id="gfs-deploy">
            <div className="ct-gfs-storage-wizard__content">
            <TaskProgress />
              <Content component="p" className="ct-gfs-storage-wizard__deploy-title">
                {hciAddon ? "기존 Pacemaker와 IPMI 펜싱을 확인하고, 선택한 공유 LUN에 GFS2를 구성합니다." : isVmCluster
                  ? "Pacemaker 클러스터와 호스트별 IPMI 펜싱 상태를 확인한 뒤 GFS2를 구성합니다."
                  : "모든 호스트를 대상으로 PCS 클러스터를 초기화하고, IPMI 기반 STONITH와 GFS 디스크 리소스를 구성합니다."}
              </Content>
              {!hciAddon && <div className="ct-gfs-storage-wizard__status-list">
                <div className={wizardStatusRowClass(deploySteps.pcs)}>
                  <WizardStepStatusLabel status={deploySteps.pcs} ariaLabel="PCS 클러스터 초기화 진행 중" />
                  <span className="ct-wizard-status-row__text">
                    {isVmCluster ? "Pacemaker 클러스터 시작 및 호스트 상태 확인" : "PCS 클러스터 초기화 및 GFS 디스크 준비"}
                  </span>
                </div>
                <div className={wizardStatusRowClass(deploySteps.stonith)}>
                  <WizardStepStatusLabel status={deploySteps.stonith} ariaLabel="IPMI STONITH 리소스 구성 진행 중" />
                  <span className="ct-wizard-status-row__text">
                    {isVmCluster ? "호스트별 IPMI 펜싱 구성 및 검증" : "IPMI STONITH 리소스 구성"}
                  </span>
                </div>
                <div className={wizardStatusRowClass(deploySteps.gfs)}>
                  <WizardStepStatusLabel status={deploySteps.gfs} ariaLabel="GFS2 리소스 생성 진행 중" />
                  <span className="ct-wizard-status-row__text">Shared VG/LV, GFS2 및 Filesystem clone 리소스 생성</span>
                </div>
                <div className={wizardStatusRowClass(deploySteps.alert)}>
                  <WizardStepStatusLabel status={deploySteps.alert} ariaLabel="PCS 알림 파일 및 alert 구성 진행 중" />
                  <span className="ct-wizard-status-row__text">PCS 알림 파일 및 alert 구성</span>
                </div>
                <div className={wizardStatusRowClass(deploySteps.profile)}>
                  <WizardStepStatusLabel status={deploySteps.profile} ariaLabel="전체 호스트 GFS 설정 적용 진행 중" />
                  <span className="ct-wizard-status-row__text">전체 호스트 GFS 설정 적용</span>
                </div>
              </div>}
              {deployMessage && (
                <Alert
                  isInline
                  variant={deployPhase === "error" ? "danger" : deployPhase === "done" ? "success" : "info"}
                  title={deployMessage}
                  className="ct-gfs-storage-wizard__inline-alert ct-gfs-storage-wizard__deploy-message"
                />
              )}
            </div>
          </WizardStep>

          <WizardStep name="완료" id="gfs-finish">
            <div className="ct-gfs-storage-wizard__content">
              <Content component="p">
                GFS 스토리지 구성을 완료하였습니다. 아래 내용을 참고하여 GFS 디스크와 PCS가 정상적으로 설정되어 작동하는지
                확인한 후, 다음 단계로 진행하시기 바랍니다.
              </Content>
              <Content component="p" className="ct-gfs-storage-wizard__section">
                모든 호스트에 GFS 구성이 완료 되었는지 확인합니다.
                <br />
                확인 명령어: <code>lsblk</code>, <code>lvs</code>, <code>vgs</code>, <code>pvs</code>
              </Content>
              <Content component="p">
                선택한 하나의 호스트에서 PCS 설정이 올바르게 완료되었는지 확인합니다.
                <br />
                확인 명령어: <code>pcs status</code>
              </Content>
              <Content component="p" className="ct-gfs-storage-wizard__section">
                {hciAddon ? <>GFS2 마운트 경로 <code>{mountPoint}</code></>
                  : "확인 결과 이상이 없다면, 클라우드센터 VM 배포를 진행해 주세요. 마법사를 종료하려면 닫기 버튼을 클릭하십시오."}
              </Content>
            </div>
          </WizardStep>
        </Wizard>
      </Modal>

      {isOpen && diskPreparationOpen && (
        <StorageDiskPreparation
          isActive
          scope="gfs"
          onClose={closeDiskPreparation}
          onContinue={closeDiskPreparation}
          onFinished={reloadGfsDisks}
        />
      )}

      <Modal
        isOpen={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        aria-label="GFS 스토리지 구성 진행"
        variant="small"
      >
        <ModalHeader title="GFS 스토리지 구성 진행" />
        <ModalBody>
          <Content component="p">{hciAddon
            ? "기존 호스트 클러스터에 필요한 IPMI 펜싱을 설정하고, 선택한 공유 LUN을 초기화해 GFS2를 추가합니다."
            : "GFS 스토리지 구성을 진행하시겠습니까?"}</Content>
        </ModalBody>
        <ModalFooter>
          <Button variant="primary" onClick={startDeploy}>
            실행
          </Button>
          <Button variant="link" onClick={() => setConfirmOpen(false)}>
            아니요
          </Button>
        </ModalFooter>
      </Modal>

      <Modal
        isOpen={cancelConfirmOpen}
        onClose={() => setCancelConfirmOpen(false)}
        aria-label="GFS 스토리지 구성 취소"
        variant="small"
      >
        <ModalHeader title="GFS 스토리지 구성 취소" />
        <ModalBody>
          <Content component="p">
            GFS 스토리지 구성을 취소하시겠습니까? 입력된 데이터는 초기화 됩니다.
          </Content>
        </ModalBody>
        <ModalFooter>
          <Button variant="primary" onClick={handleClose}>
            실행
          </Button>
          <Button variant="link" onClick={() => setCancelConfirmOpen(false)}>
            아니요
          </Button>
        </ModalFooter>
      </Modal>
      <ValidationErrorModal
        isOpen={Boolean(validationMessage)}
        message={validationMessage}
        onClose={() => setValidationMessage("")}
      />
    </>
  );
}
