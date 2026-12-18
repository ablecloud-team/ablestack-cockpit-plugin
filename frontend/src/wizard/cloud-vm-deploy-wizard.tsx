import React from "react";
import NicSelect from "../components/common/NicSelect";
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
  Checkbox,
  TextInput,
  TextArea,
  FormSelect,
  FormSelectOption,
  Button,
  DescriptionList,
  DescriptionListGroup,
  DescriptionListTerm,
  DescriptionListDescription,
  Alert,
} from "@patternfly/react-core";
import { InfoCircleIcon } from "@patternfly/react-icons";

import ValidationErrorModal from "../components/common/ValidationErrorModal";
import WizardStepStatusLabel, { wizardStatusRowClass } from "../components/common/WizardStepStatus";
import { fetchClusterConfigProfile } from "../services/api/cluster-config";
import {
  checkClusterHealth,
  initializeCCVM,
  createCCVMCloudInit,
  createCCVM,
  startCCVM,
  registerCCVMLicense,
} from "../services/api/cloud-vm-deploy";
import { fetchNicInventory, managementBridgeSelection, type InventorySelectOption } from "../services/api/inventory";
import { fetchCurrentHostname } from "../services/host";
import { selectionPrompt } from "../utils/selection";
import { VM_CPU_OPTIONS, VM_MEMORY_OPTIONS } from "./vm-compute-options";
import "./cloud-vm-deploy-wizard.scss";
import {
  duplicateMessage,
  getIpFromCidr,
  isIntegerInRange,
  isIpv4,
  isHostname,
  optionalIpv4,
  requireHostname,
  requireIpv4Cidr,
} from "./validation";

type HostsFileMode = "existing" | "new";
type ClusterType = "powerflex" | "ablestack-hci" | "ablestack-vm" | "ablestack-standalone" | "ablestack-hci-filesystem";
type InventoryLoadState = "idle" | "loading" | "success" | "error";
type CloudVmDeployPhase = "idle" | "running" | "success" | "error";
type CloudVmDeployStep = "health" | "initialize" | "cloudinit" | "xml" | "setup" | "license";
type CloudVmDeployStepStatus = "pending" | "running" | "succeeded" | "failed";

const INITIAL_DEPLOY_STEP_STATES: Record<CloudVmDeployStep, CloudVmDeployStepStatus> = {
  health: "pending",
  initialize: "pending",
  cloudinit: "pending",
  xml: "pending",
  setup: "pending",
  license: "pending",
};

interface SelectOption {
  value: string;
  label: string;
}

interface ClusterHostRow {
  hostName: string;
  hostIp: string;
  scvmMgmtIp: string;
  hostPnIp: string;
  scvmPnIp: string;
  hostCnIp: string;
}

interface CloudVmDeployWizardModalProps {
  isOpen: boolean;
  onClose: () => void;
  clusterType?: ClusterType;
  onCompleted?: () => void;
  onUseExternal?: () => void;
}

const DEFAULT_HOSTS: ClusterHostRow[] = [
  {
    hostName: "",
    hostIp: "",
    scvmMgmtIp: "",
    hostPnIp: "",
    scvmPnIp: "",
    hostCnIp: "",
  }
];

const ROOT_DISK = "650 GiB (THIN Provisioning)";
const DEFAULT_CLUSTER_SENSITIVITY = "30";

const EMPTY_BRIDGE_OPTIONS: InventorySelectOption[] = [
  { value: "", label: selectionPrompt("Bridge") },
];

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export default function CloudVmDeployWizardModal({
  isOpen,
  onClose,
  clusterType = "ablestack-hci",
  onCompleted,
  onUseExternal,
}: CloudVmDeployWizardModalProps) {
  const [clusterSensitivity, setClusterSensitivity] = React.useState(DEFAULT_CLUSTER_SENSITIVITY);
  const [cpu, setCpu] = React.useState("8");
  const [memory, setMemory] = React.useState("16");
  const [mgmtBridge, setMgmtBridge] = React.useState("");
  const [svcEnabled, setSvcEnabled] = React.useState(false);
  const [svcBridge, setSvcBridge] = React.useState("");
  const [bridgeOptions, setBridgeOptions] = React.useState<InventorySelectOption[]>(EMPTY_BRIDGE_OPTIONS);
  const [nicLoadState, setNicLoadState] = React.useState<InventoryLoadState>("idle");
  const [nicLoadError, setNicLoadError] = React.useState("");

  const hostsFileMode: HostsFileMode = "existing";
  const [currentHostname, setCurrentHostname] = React.useState("");
  const [hostCount, setHostCount] = React.useState(3);
  const [hosts, setHosts] = React.useState<ClusterHostRow[]>(DEFAULT_HOSTS);
  const [clusterConfigLoadError, setClusterConfigLoadError] = React.useState("");
  const [clusterConfigLoaded, setClusterConfigLoaded] = React.useState(false);

  const [ccvmHostname, setCcvmHostname] = React.useState("ccvm");
  const [mgmtIp, setMgmtIp] = React.useState(""); // 10.10.1.10/16
  const [mgmtGateway, setMgmtGateway] = React.useState("");
  const [mgmtDns, setMgmtDns] = React.useState("");
  const [svcIp, setSvcIp] = React.useState("");
  const [svcGateway, setSvcGateway] = React.useState("");
  const [svcDns, setSvcDns] = React.useState("");

  const [reviewOpen, setReviewOpen] = React.useState({
    appliance: true,
    additional: true,
  });
  const [disableNav, setDisableNav] = React.useState(false);
  const [showDeployConfirm, setShowDeployConfirm] = React.useState(false);
  const [showCancelConfirm, setShowCancelConfirm] = React.useState(false);
  const [isDeployStarted, setIsDeployStarted] = React.useState(false);
  const [isDeployFinished, setIsDeployFinished] = React.useState(false);
  const [deployPhase, setDeployPhase] = React.useState<CloudVmDeployPhase>("idle");
  const [deployMessage, setDeployMessage] = React.useState("");
  const [deployStepStates, setDeployStepStates] = React.useState(INITIAL_DEPLOY_STEP_STATES);
  const [validationMessage, setValidationMessage] = React.useState("");
  const deployNextStepRef = React.useRef<(() => void) | null>(null);
  const isVmClusterType = clusterType === "ablestack-vm";
  const isHciClusterType = clusterType === "powerflex" || clusterType === "ablestack-hci" || clusterType === "ablestack-hci-filesystem";
  const cloudVmDeploySteps: Array<{ id: CloudVmDeployStep; label: string }> = [
    {
      id: "health",
      label: isHciClusterType
        ? "호스트 및 SCVM 상태 체크"
        : "호스트 상태 체크",
    },
    { id: "initialize", label: "클라우드센터 초기화" },
    { id: "cloudinit", label: "가상머신 초기 설정 이미지 생성" },
    { id: "xml", label: "클라우드센터 가상머신 생성" },
    { id: "setup", label: "OS 이미지 적재 및 가상머신 시작" },
    { id: "license", label: "가상머신 초기 설정 확인 및 라이선스 등록" },
  ];

  const applyCurrentHostname = React.useCallback((hostname: string) => {
    if (!hostname) return;
    setCurrentHostname(hostname);
  }, []);

  const resetState = React.useCallback(() => {
    setClusterSensitivity(DEFAULT_CLUSTER_SENSITIVITY);
    setCpu("8");
    setMemory("16");
    setMgmtBridge("");
    setSvcEnabled(false);
    setSvcBridge("");
    setBridgeOptions(EMPTY_BRIDGE_OPTIONS);
    setNicLoadState("idle");
    setNicLoadError("");
    setHostCount(3);
    setHosts(DEFAULT_HOSTS);
    setClusterConfigLoadError("");
    setClusterConfigLoaded(false);
    setCurrentHostname("");
    setCcvmHostname("ccvm");
    setMgmtIp(""); // 10.10.1.10/16
    setMgmtGateway("");
    setMgmtDns("");
    setSvcIp("");
    setSvcGateway("");
    setSvcDns("");
    setReviewOpen({ appliance: true, additional: true });
    setDisableNav(false);
    setShowDeployConfirm(false);
    setShowCancelConfirm(false);
    setIsDeployStarted(false);
    setIsDeployFinished(false);
    setDeployPhase("idle");
    setDeployMessage("");
    setDeployStepStates(INITIAL_DEPLOY_STEP_STATES);
    setValidationMessage("");
    fetchCurrentHostname()
      .then(applyCurrentHostname)
      .catch(() => undefined);
  }, [applyCurrentHostname]);

  const handleClose = () => {
    onClose();
    resetState();
  };

  const requestClose = () => {
    if (isDeployFinished || deployPhase === "success") {
      handleClose();
      return;
    }
    setShowCancelConfirm(true);
  };

  React.useEffect(() => {
    if (!isOpen) return;

    fetchCurrentHostname()
      .then(applyCurrentHostname)
      .catch(() => undefined);
  }, [applyCurrentHostname, isOpen]);

  React.useEffect(() => {
    if (!isOpen) return;

    let isActive = true;

    setNicLoadState("loading");
    setNicLoadError("");

    fetchNicInventory()
      .then((inventory) => {
        if (!isActive) return;
        setBridgeOptions(inventory.bridges.length > 0 ? inventory.bridges : EMPTY_BRIDGE_OPTIONS);
        setMgmtBridge((previous) => managementBridgeSelection(inventory.bridges, previous));
        setNicLoadState("success");
      })
      .catch((error) => {
        if (!isActive) return;
        setBridgeOptions(EMPTY_BRIDGE_OPTIONS);
        setMgmtBridge("");
        setSvcBridge("");
        setNicLoadState("error");
        setNicLoadError(error instanceof Error ? error.message : "NIC 목록을 불러오지 못했습니다.");
      });

    return () => {
      isActive = false;
    };
  }, [isOpen]);

  React.useEffect(() => {
    if (!isOpen || nicLoadState !== "success") return;
    setSvcBridge((prev) => bridgeOptions.some((option) => option.value === prev && option.value !== mgmtBridge)
      ? prev : "");
  }, [bridgeOptions, isOpen, mgmtBridge, nicLoadState]);

  React.useEffect(() => {
    if (!isOpen || hostsFileMode !== "existing") return;

    let isActive = true;
    setClusterConfigLoadError("");
    setClusterConfigLoaded(false);

    fetchClusterConfigProfile()
      .then((profile) => {
        if (!isActive) return;

        const profileHosts = profile.hosts
          .map((host) => ({
            hostName: host.hostname,
            hostIp: host.ablecube,
            scvmMgmtIp: host.scvmMngt,
            hostPnIp: host.ablecubePn,
            scvmPnIp: host.scvm,
            hostCnIp: host.scvmCn,
          }))
          .filter((host) => host.hostName || host.hostIp);

        if (profileHosts.length > 0) {
          setHosts(profileHosts);
          setHostCount(Math.max(1, profileHosts.length));
        }
        setCcvmHostname("ccvm");
        if (profile.ccvmIp) {
          setMgmtIp(
            profile.managementCidr
              ? `${profile.ccvmIp}/${profile.managementCidr}`
              : profile.ccvmIp
          );
        }
        if (profile.managementGateway) setMgmtGateway(profile.managementGateway);
        if (profile.managementDns) setMgmtDns(profile.managementDns);
        setClusterConfigLoaded(profileHosts.length > 0);
      })
      .catch((error) => {
        if (!isActive) return;
        setClusterConfigLoadError(
          error instanceof Error ? error.message : "cluster.json 정보를 불러오지 못했습니다."
        );
      });

    return () => {
      isActive = false;
    };
  }, [hostsFileMode, isOpen]);

  const updateHost = (index: number, key: keyof ClusterHostRow, value: string) => {
    setHosts((prev) => prev.map((host, hostIndex) => (
      hostIndex === index ? { ...host, [key]: value } : host
    )));
  };

  const getOptionLabel = (options: SelectOption[], value: string) =>
    options.find((option) => option.value === value)?.label || value || "미입력";

  const selectedResourceLabel = (options: SelectOption[], value: string) =>
    options.find((option) => option.value === value)?.label || "미선택";

  const buildHostsPreview = () => {
    const lines: string[] = [];
    if (mgmtIp.split("/")[0]) {
      lines.push(`${mgmtIp.split("/")[0]} ccvm-mngt ccvm`);
    }
    hosts.slice(0, hostCount).forEach((row, index) => {
      const hostAlias = row.hostName === currentHostname ? "\tablecube" : "";
      const hostIndex = index + 1;
      if (row.hostIp) {
        lines.push(`${row.hostIp}\t${row.hostName}${hostAlias}`);
      }
      if (isHciClusterType) {
        if (row.scvmMgmtIp) {
          lines.push(`${row.scvmMgmtIp}\tscvm${hostIndex}-mngt${row.hostName === currentHostname ? "\tscvm-mngt" : ""}`);
        }
        if (row.hostPnIp) {
          lines.push(`${row.hostPnIp}\tpn-ablecube${hostIndex}${row.hostName === currentHostname ? "\tpn-ablecube" : ""}`);
        }
        if (row.scvmPnIp) {
          lines.push(`${row.scvmPnIp}\tscvm${hostIndex}${row.hostName === currentHostname ? "\tscvm" : ""}`);
        }
        if (row.hostCnIp) {
          lines.push(`${row.hostCnIp}\tcn-scvm${hostIndex}${row.hostName === currentHostname ? "\tcn-scvm" : ""}`);
        }
      }
    });
    return lines.join("\n");
  };

  const networkConfigLabel = svcEnabled ? "관리네트워크, 서비스네트워크" : "관리네트워크";

  const validateCloudVmDeploy = () => {
    const sensitivity = Number(clusterSensitivity);
    const profileRows = hosts.slice(0, hostCount);

    if (hostsFileMode === "existing" && clusterConfigLoadError) {
      return `cluster.json 정보를 확인해주세요. ${clusterConfigLoadError}`;
    }
    if (isVmClusterType && (!Number.isFinite(sensitivity) || !isIntegerInRange(clusterSensitivity, 5, 300))) {
      return "클러스터 민감도는 5~300초 범위로 입력해야 합니다.";
    }
    if (!cpu) return "CPU를 선택해주세요.";
    if (!memory) return "Memory를 선택해주세요.";
    if (nicLoadState === "error") return `NIC 정보를 확인해주세요. ${nicLoadError}`;
    if (!mgmtBridge) return "관리네트워크 Bridge를 선택해주세요.";
    if (svcEnabled && !svcBridge) return "서비스네트워크 Bridge를 선택해주세요.";

    for (let index = 0; index < profileRows.length; index += 1) {
      const row = profileRows[index];
      const hostLabel = `${index + 1}번 호스트`;
      if (hostsFileMode === "existing") {
        if (!row.hostName || !row.hostIp) {
          return "cluster.json의 호스트 정보를 확인해주세요.";
        }
        if (!isHostname(row.hostName)) return `${hostLabel} 호스트명 입력 형식을 확인해주세요.`;
        if (!isIpv4(row.hostIp)) return `${hostLabel} 호스트 IP 형식을 확인해주세요.`;
        if (isHciClusterType && !row.scvmMgmtIp) return `${hostLabel} SCVM MNGT IP 정보를 확인해주세요.`;
        if (isHciClusterType && !row.hostPnIp) return `${hostLabel} 호스트 PN IP 정보를 확인해주세요.`;
        if (isHciClusterType && !row.scvmPnIp) return `${hostLabel} SCVM PN IP 정보를 확인해주세요.`;
        if (isHciClusterType && !row.hostCnIp) return `${hostLabel} SCVM CN IP 정보를 확인해주세요.`;
        if (isHciClusterType && !isIpv4(row.scvmMgmtIp)) return `${hostLabel} SCVM MNGT IP 형식을 확인해주세요.`;
        if (isHciClusterType && !isIpv4(row.hostPnIp)) return `${hostLabel} 호스트 PN IP 형식을 확인해주세요.`;
        if (isHciClusterType && !isIpv4(row.scvmPnIp)) return `${hostLabel} SCVM PN IP 형식을 확인해주세요.`;
        if (isHciClusterType && !isIpv4(row.hostCnIp)) return `${hostLabel} SCVM CN IP 형식을 확인해주세요.`;
        continue;
      }
      if (!row.hostName || !row.hostIp) {
        return "클러스터 구성 프로파일의 호스트명/IP 정보를 확인해주세요.";
      }
      if (!isHostname(row.hostName)) return `${hostLabel} 호스트명 입력 형식을 확인해주세요.`;
      if (!isIpv4(row.hostIp)) return `${hostLabel} 호스트 IP 형식을 확인해주세요.`;
      if (isHciClusterType && (!row.scvmMgmtIp || !row.hostPnIp || !row.scvmPnIp || !row.hostCnIp)) {
        return "HCI 클러스터 구성 프로파일의 SCVM 및 PN/CN IP 정보를 확인해주세요.";
      }
      if (isHciClusterType && !isIpv4(row.scvmMgmtIp)) return `${hostLabel} SCVM MNGT IP 형식을 확인해주세요.`;
      if (isHciClusterType && !isIpv4(row.hostPnIp)) return `${hostLabel} 호스트 PN IP 형식을 확인해주세요.`;
      if (isHciClusterType && !isIpv4(row.scvmPnIp)) return `${hostLabel} SCVM PN IP 형식을 확인해주세요.`;
      if (isHciClusterType && !isIpv4(row.hostCnIp)) return `${hostLabel} SCVM CN IP 형식을 확인해주세요.`;
    }

    const hostNameMessage = requireHostname(ccvmHostname, "클라우드센터 가상머신의 호스트명");
    if (hostNameMessage) return hostNameMessage;
    const mgmtIpMessage = requireIpv4Cidr(mgmtIp, "관리 NIC IP");
    if (mgmtIpMessage) return mgmtIpMessage;
    const mgmtGatewayMessage = optionalIpv4(mgmtGateway, "관리 NIC Gateway");
    if (mgmtGatewayMessage) return mgmtGatewayMessage;
    const mgmtDnsMessage = optionalIpv4(mgmtDns, "관리 NIC DNS");
    if (mgmtDnsMessage) return mgmtDnsMessage;

    if (svcEnabled) {
      const svcIpMessage = requireIpv4Cidr(svcIp, "서비스 NIC IP");
      if (svcIpMessage) return svcIpMessage;
      if (!isIpv4(svcGateway)) return "서비스 NIC Gateway 형식을 확인해주세요.";
      const svcDnsMessage = optionalIpv4(svcDns, "서비스 NIC DNS");
      if (svcDnsMessage) return svcDnsMessage;
    }

    const duplicateProfileIpMessage = duplicateMessage(
      [
        ...profileRows.flatMap((row) => isHciClusterType
          ? [row.hostIp, row.scvmMgmtIp, row.hostPnIp, row.scvmPnIp, row.hostCnIp]
          : [row.hostIp]),
        getIpFromCidr(mgmtIp),
        svcEnabled ? getIpFromCidr(svcIp) : "",
      ],
      "중복된 IP가 존재합니다."
    );
    if (duplicateProfileIpMessage) return duplicateProfileIpMessage;
    return "";
  };

  const completeDeploy = () => {
    setDeployPhase("success");
    setDeployMessage("클라우드센터 가상머신 배포가 완료되었습니다.");
    setDisableNav(false);
    onCompleted?.();
  };

  const updateDeployStep = (step: CloudVmDeployStep, status: CloudVmDeployStepStatus) => {
    setDeployStepStates((current) => ({ ...current, [step]: status }));
  };

  const runDeployStep = async (step: CloudVmDeployStep, operation: () => Promise<void>) => {
    updateDeployStep(step, "running");
    const guidance: Record<CloudVmDeployStep, string> = {
      health: "호스트와 필요한 스토리지의 연결 상태를 확인하고 있습니다.",
      initialize: "이전 클라우드센터 가상머신 설정을 정리하고 배포를 준비하고 있습니다.",
      cloudinit: "네트워크와 접속 정보가 담긴 가상머신 초기 설정 이미지를 생성하고 있습니다.",
      xml: "CPU, 메모리, 네트워크 설정으로 가상머신 정의를 생성하고 있습니다.",
      setup: clusterType === "ablestack-vm"
        ? "OS 이미지를 GFS2 공유 볼륨에 복사하고 가상머신을 시작합니다."
        : clusterType === "ablestack-standalone"
          ? "OS 이미지를 로컬 볼륨에 복사하고 가상머신을 시작합니다."
          : "OS 이미지를 RBD로 변환하고 가상머신을 시작합니다.",
      license: "가상머신 부팅과 초기 설정이 완료되기를 기다린 후 라이선스를 등록합니다. 진행 로그에서 대기 상태를 확인할 수 있습니다.",
    };
    setDeployMessage(guidance[step]);
    try {
      await operation();
      updateDeployStep(step, "succeeded");
    } catch (error) {
      updateDeployStep(step, "failed");
      throw error;
    }
  };

  const startCloudVmDeploy = async (retryLicenseOnly = false) => {
    if (!retryLicenseOnly) {
      const validationError = validateCloudVmDeploy();
      if (validationError) {
        setValidationMessage(validationError);
        setShowDeployConfirm(false);
        return;
      }
    }

    setValidationMessage("");
    setShowDeployConfirm(false);
    setIsDeployStarted(true);
    setDisableNav(true);
    setDeployPhase("running");
    if (!retryLicenseOnly) {
      setDeployMessage("클라우드센터 가상머신 배포를 시작하고 있습니다.");
      setDeployStepStates(INITIAL_DEPLOY_STEP_STATES);
      deployNextStepRef.current?.();
    }

    try {
      if (!retryLicenseOnly) {
        await runDeployStep("health", () => checkClusterHealth(isHciClusterType ? "host,scvm" : "host"));
        await runDeployStep("initialize", initializeCCVM);
        await runDeployStep("cloudinit", () => createCCVMCloudInit({
          mgmt_ip: mgmtIp, mgmt_gw: mgmtGateway, dns: mgmtDns,
          ...(svcEnabled ? {
              sn_nic: svcBridge,
              sn_ip: getIpFromCidr(svcIp),
              sn_prefix: Number(svcIp.split("/")[1]),
              sn_gw: svcGateway,
              ...(svcDns ? { sn_dns: svcDns } : {}),
            } : {}),
        }));
        await runDeployStep("xml", () => createCCVM({
          cpu: Number(cpu),
          memory: Number(memory),
          ...(isVmClusterType ? { gfs_mount_point: "/mnt/glue-gfs" } : {}),
          management_network_bridge: mgmtBridge,
          ...(svcEnabled ? { service_network_bridge: svcBridge } : {}),
        }));
        await runDeployStep("setup", startCCVM);
      }
      await runDeployStep("license", registerCCVMLicense);
      completeDeploy();
    } catch (error) {
      setDeployPhase("error");
      setDisableNav(false);
      setDeployMessage(`클라우드센터 가상머신 배포에 실패했습니다: ${errorMessage(error)}`);
    }
  };

  const wizardFooter = (
    activeStep: any,
    goToNextStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>,
    goToPrevStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>,
    close: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>
  ) => {
    if (!activeStep) return null;
    const stepId = String(activeStep.id);
    const isFirst = stepId === "cloud-vm-overview";
    const isReview = stepId === "cloud-vm-review";
    const isDeploy = stepId === "cloud-vm-deploy";
    const isFinish = stepId === "cloud-vm-finish";

    if (isDeploy) {
      const retryLicenseOnly = deployStepStates.setup === "succeeded" && deployStepStates.license === "failed";
      const deployButtonLabel = retryLicenseOnly ? "라이선스 다시 등록" : "다시 구성";
      return (
        <div className="ct-cloud-vm-wizard__footer">
          <Button
            variant="primary"
            isDisabled={deployPhase === "idle" || deployPhase === "running"}
            onClick={() => {
              if (deployPhase === "error") {
                void startCloudVmDeploy(retryLicenseOnly);
                return;
              }
              setIsDeployFinished(true);
              goToNextStep();
            }}
          >
            {deployPhase === "error" ? deployButtonLabel : "완료"}
          </Button>
        </div>
      );
    }

    return (
      <div className="ct-cloud-vm-wizard__footer">
        {!isFinish && (
          <Button
            variant="primary"
            onClick={() => {
              if (isReview) {
                deployNextStepRef.current = goToNextStep;
                setShowDeployConfirm(true);
                return;
              }
              goToNextStep();
            }}
          >
            {isReview ? "구성" : "다음"}
          </Button>
        )}
        {!isFirst && !isFinish && (
          <Button variant="secondary" onClick={goToPrevStep}>
            이전
          </Button>
        )}
        {!isFinish && (
          <Button variant="link" onClick={() => setShowCancelConfirm(true)}>
            취소
          </Button>
        )}
        {isFinish && (
          <Button variant="primary" onClick={handleClose}>
            닫기
          </Button>
        )}
      </div>
    );
  };

  return (
    <>
      <Modal
        isOpen={isOpen}
        variant="large"
        aria-label="클라우드센터 가상머신 배포 마법사"
        className="ct-cloud-vm-wizard__modal"
      >
        <Wizard
          onClose={requestClose}
          onSave={handleClose}
          width="100%"
          navAriaLabel="클라우드센터 가상머신 배포 단계"
          isVisitRequired
          className={[
              "ct-cloud-vm-wizard",
              disableNav ? "ct-cloud-vm-wizard--nav-locked" : "",
              isDeployStarted ? "ct-wizard--execution-visible" : "",
              isDeployFinished ? "ct-wizard--complete-visible" : "",
          ].join(" ")}
          footer={wizardFooter}
          onStepChange={(_event, currentStep) => {
            const stepId = String(currentStep.id);
            setDisableNav(stepId === "cloud-vm-deploy" || stepId === "cloud-vm-finish");
          }}
          header={
            <div className="ct-cloud-vm-wizard__header">
              <div>
                <Title headingLevel="h1" size="2xl" className="ct-cloud-vm-wizard__title">
                  ABLESTACK 클라우드센터 VM 배포 마법사
                </Title>
                <Content className="ct-cloud-vm-wizard__subtitle">
                  <Content component="p">
                    ABLESTACK 클러스터에 클라우드센터를 실행하는 가상머신 어플라이언스를 배포합니다.
                  </Content>
                </Content>
              </div>
              <button
                type="button"
                className="ct-cloud-vm-wizard__close"
                aria-label="Close"
                onClick={requestClose}
              >
                ×
              </button>
            </div>
          }
        >
          <WizardStep name="개요" id="cloud-vm-overview">
            <div className="ct-cloud-vm-wizard__content">
              <Content>
                <Content component="p">
                  클라우드센터 VM을 배포하기 위해 필요한 정보를 다음과 같이 마법사를 통해 입력받습니다.
                </Content>
                <Content component="ul">
                  <Content component="li">클라우드센터 VM의 HA 구성은 호스트 PN IP 정보를 기준으로 자동 적용됩니다.</Content>
                  <Content component="li">클라우드센터 VM의 CPU, Memory, Disk, Network에 대한 정보</Content>
                  <Content component="li">가상머신의 호스트명 등의 네트워크 정보</Content>
                  <Content component="li">호스트 및 가상머신 네트워크 연결을 위한 구성 정보</Content>
                </Content>
                <Content component="p">
                  필요한 정보를 먼저 준비하십시오. 정보가 준비되었다면 "다음" 버튼을 눌러 클라우드센터 VM 배포를 시작합니다.
                </Content>
              </Content>
              {onUseExternal && (
                <section className="ct-cloud-vm-wizard__existing-center" aria-labelledby="cloud-vm-existing-center-title">
                  <Title id="cloud-vm-existing-center-title" headingLevel="h2" size="lg">기존 클라우드센터 사용</Title>
                  <Content>
                    <Content component="p">
                      다른 클러스터에서 운영 중인 클라우드센터(Mold)에 연결하면, 이 클러스터의 클라우드센터 가상머신 배포와 구성을 건너뜁니다.
                    </Content>
                    <Content component="ol">
                      <Content component="li">기존 클라우드센터의 HTTPS 주소를 입력합니다.</Content>
                      <Content component="li">기존 Mold의 Zone에 이 클러스터를 별도로 추가하고, 호스트와 기본 스토리지를 등록합니다.</Content>
                      <Content component="li">ABLESTACK 마법사에서 ‘등록 완료’를 눌러 연결을 마칩니다.</Content>
                    </Content>
                  </Content>
                  <Button variant="secondary" onClick={onUseExternal}>기존 클라우드센터 연결</Button>
                </section>
              )}
            </div>
          </WizardStep>

          <WizardStep
            name="클라우드센터 VM 설정"
            id="cloud-vm-appliance"
            steps={[
              ...(isVmClusterType ? [
                <WizardStep name="클러스터 민감도" id="cloud-vm-cluster-sync-mechanism" key="cloud-vm-cluster-sync-mechanism">
                  <div className="ct-cloud-vm-wizard__content">
                    <Content>
                      <Content component="p">
                        <strong>클라우드센터 VM</strong>에서 클러스터 노드 간 동기화는 중요한 역할을 합니다.
                        이를 통해 통신의 순서와 타이밍을 제어하고, 리더 노드를 결정하며, 장애 복구를 지원합니다.
                      </Content>
                      <Content component="ul">
                        <Content component="li">통신 순서 제어: 다수 노드가 동시에 데이터를 전송할 때 데이터 충돌을 방지합니다.</Content>
                        <Content component="li">타이밍 동기화: 각 노드는 Token을 통해 동기화된 시간 기준으로 작업을 수행합니다.</Content>
                        <Content component="li">장애 복구: Token 전달 상태를 기반으로 장애를 감지하고 복구를 시도합니다.</Content>
                      </Content>
                    </Content>
                    <Form className="ct-cloud-vm-wizard__section ct-cloud-vm-wizard__form-horizontal" isHorizontal>
                      <FormGroup label="클러스터 민감도(초)" isRequired fieldId="cloud-vm-sensitivity">
                        <div className="ct-cloud-vm-wizard__sensitivity-field">
                          <TextInput
                            id="cloud-vm-sensitivity"
                            className="ct-cloud-vm-wizard__sensitivity-input"
                            type="number"
                            min="5"
                            max="300"
                            value={clusterSensitivity}
                            onChange={(_event, value) => setClusterSensitivity(String(value))}
                          />
                        </div>
                      </FormGroup>
                    </Form>
                    <Alert
                      isInline
                      title="클러스터 민감도 설정 시 참고사항"
                      variant="info"
                      customIcon={<InfoCircleIcon />}
                      className="ct-cloud-vm-wizard__info"
                    >
                      <Content component="p">
                        안정적인 클러스터 동작을 위해서는 최소 5초에서 최대 5분(300초)의 시간 범위 내에서 네트워크 품질을 유지하는 것이 권장됩니다.
                      </Content>
                      <Content component="p">
                        클러스터 환경의 규모나 복잡성에 따라 Token 전파 시간과 장애 복구 시간이 달라질 수 있습니다.
                      </Content>
                    </Alert>
                  </div>
                </WizardStep>,
              ] : []),
              <WizardStep name="컴퓨트" id="cloud-vm-compute" key="cloud-vm-compute">
                <div className="ct-cloud-vm-wizard__content">
                  <Content>
                    <Content component="p">
                      클라우드센터 VM의 CPU 및 Memory, ROOT Disk 등의 정보를 설정합니다.
                      아래의 항목에 적합한 값을 선택하여 입력하십시오.
                    </Content>
                  </Content>
                  <Form className="ct-cloud-vm-wizard__section ct-cloud-vm-wizard__form-horizontal" isHorizontal>
                    <FormGroup label="CPU" isRequired fieldId="cloud-vm-cpu">
                      <FormSelect id="cloud-vm-cpu" value={cpu} onChange={(_event, value) => setCpu(String(value))}>
                        {VM_CPU_OPTIONS.map((option) => (
                          <FormSelectOption key={option.value} value={option.value} label={option.label} />
                        ))}
                      </FormSelect>
                    </FormGroup>
                    <FormGroup label="Memory" isRequired fieldId="cloud-vm-memory">
                      <FormSelect
                        id="cloud-vm-memory"
                        value={memory}
                        onChange={(_event, value) => setMemory(String(value))}
                      >
                        {VM_MEMORY_OPTIONS.map((option) => (
                          <FormSelectOption key={option.value} value={option.value} label={option.label} />
                        ))}
                      </FormSelect>
                    </FormGroup>
                    <FormGroup label="ROOT Disk" fieldId="cloud-vm-root-disk">
                      <TextInput id="cloud-vm-root-disk" value={ROOT_DISK} readOnly />
                    </FormGroup>
                  </Form>
                  <Alert
                    isInline
                    title="컴퓨트 자원 구성 시 참고사항"
                    variant="info"
                    customIcon={<InfoCircleIcon />}
                    className="ct-cloud-vm-wizard__info"
                  >
                    <Content component="p">
                      클라우드센터 VM의 Compute 자원은 클라우드센터가 관리해야 할 호스트의 수에 따라 탄력적으로 선택합니다.
                    </Content>
                    <Content component="p">
                      가상머신이 컨트롤 할 호스트의 수가 10개 미만이면 8 vCore를, 그 이상이면 16 vCore 이상을 선택하십시오.
                      메모리는 컨트롤할 호스트의 수가 10개 미만이면 16 GiB를, 10 ~ 20개 이면 32 GiB를, 21개 이상이면 64 GiB를 선택해야 합니다.
                    </Content>
                    <Content component="p">
                      ROOT Disk는 Thin Provisioning 방식으로 제공됩니다.
                    </Content>
                  </Alert>
                </div>
              </WizardStep>,
              <WizardStep name="네트워크" id="cloud-vm-network" key="cloud-vm-network">
                <div className="ct-cloud-vm-wizard__content">
                  <Content>
                    <Content component="p">
                      클라우드센터 VM이 사용할 관리 네트워크용 NIC 정보를 설정합니다.
                      아래의 항목에 적합한 값을 선택하여 입력하십시오.
                    </Content>
                  </Content>
                  {nicLoadState === "loading" && (
                    <Alert
                      isInline
                      variant="info"
                      title="NIC 목록을 불러오는 중입니다."
                      className="ct-cloud-vm-wizard__info"
                    />
                  )}
                  {nicLoadState === "error" && (
                    <Alert
                      isInline
                      variant="danger"
                      title="NIC 목록을 불러오지 못했습니다."
                      className="ct-cloud-vm-wizard__info"
                    >
                      {nicLoadError}
                    </Alert>
                  )}
                  <Form className="ct-cloud-vm-wizard__section ct-cloud-vm-wizard__form-horizontal" isHorizontal>
                    <FormGroup label="네트워크 구성" isRequired fieldId="cloud-vm-network-config">
                      <div className="ct-cloud-vm-wizard__stacked-checks">
                        <Checkbox
                          id="cloud-vm-mgmt-enabled"
                          label="관리네트워크"
                          isChecked
                          isDisabled
                        />
                        <Checkbox
                          id="cloud-vm-svc-enabled"
                          label="서비스네트워크"
                          isChecked={svcEnabled}
                          onChange={(_event, checked) => setSvcEnabled(checked)}
                        />
                      </div>
                    </FormGroup>
                    <FormGroup label="관리네트워크" isRequired fieldId="cloud-vm-mgmt-bridge">
                      <NicSelect
                        id="cloud-vm-mgmt-bridge"
                        value={mgmtBridge}
                        onChange={setMgmtBridge}
                        options={bridgeOptions}
                        placeholder={selectionPrompt("관리네트워크 Bridge")}
                      />
                    </FormGroup>
                    <FormGroup label="서비스네트워크" isRequired fieldId="cloud-vm-svc-bridge">
                      <NicSelect
                        id="cloud-vm-svc-bridge"
                        value={svcBridge}
                        onChange={setSvcBridge}
                        options={bridgeOptions.filter((option) => !option.value || option.value !== mgmtBridge)}
                        placeholder={selectionPrompt("서비스네트워크 Bridge")}
                        isDisabled={!svcEnabled}
                      />
                    </FormGroup>
                  </Form>
                  <Alert
                    isInline
                    title="네트워크 구성 시 참고사항"
                    variant="info"
                    customIcon={<InfoCircleIcon />}
                    className="ct-cloud-vm-wizard__info"
                  >
                    <Content component="p">
                      클라우드센터에 접근하고자 하는 네트워크 위치에 따라 가상머신에 할당할 네트워크와 네트워크의 상위 브릿지를 선택합니다.
                      관리네트워크는 호스트를 관리하기 위해 필수적인 네트워크이며 기본 선택되어 있고, 선택 여부를 변경할 수 없습니다.
                    </Content>
                    <Content component="p">
                      가상머신에 네트워크를 할당하기 전에 반드시 상위 브릿지를 먼저 생성해야 합니다.
                    </Content>
                  </Alert>
                </div>
              </WizardStep>,
            ]}
          />

          <WizardStep name="클러스터 및 네트워크 정보" id="cloud-vm-additional">
            <div className="ct-cloud-vm-wizard__content">
              <div className="ct-cloud-vm-wizard__table-wrap">
                <div className="ct-cloud-vm-wizard__table-title">클러스터 구성 프로파일</div>
                {(clusterConfigLoadError || !clusterConfigLoaded) && (
                  <Alert
                    isInline
                    title={
                      clusterConfigLoadError
                        ? "cluster.json 정보를 불러오지 못했습니다."
                        : "cluster.json 정보를 불러오는 중입니다."
                    }
                    variant={clusterConfigLoadError ? "warning" : "info"}
                    className="ct-cloud-vm-wizard__info"
                  />
                )}
                <table className="ct-cloud-vm-wizard__table" aria-label="클러스터 구성 프로파일">
                  <thead>
                    <tr>
                      <th>순번</th>
                      <th>호스트명</th>
                      <th>호스트 IP</th>
                      {isHciClusterType && (
                        <>
                          <th>SCVM<br />MNGT IP</th>
                          <th>호스트 PN IP</th>
                          <th>SCVM PN IP</th>
                          <th>SCVM CN IP</th>
                        </>
                      )}
                    </tr>
                  </thead>
                  <tbody>
                    {hosts.slice(0, hostCount).map((row, idx) => (
                      <tr key={`cloud-vm-host-row-${idx}`}>
                        <td>{idx + 1}</td>
                        <td>
                          <TextInput
                            aria-label={`호스트명 ${idx + 1}`}
                            value={row.hostName}
                            isDisabled={hostsFileMode === "existing"}
                            onChange={(_event, value) => updateHost(idx, "hostName", value)}
                          />
                        </td>
                        <td>
                          <TextInput
                            aria-label={`호스트 IP ${idx + 1}`}
                            value={row.hostIp}
                            isDisabled={hostsFileMode === "existing"}
                            onChange={(_event, value) => updateHost(idx, "hostIp", value)}
                          />
                        </td>
                        {isHciClusterType && (
                          <>
                            <td>
                              <TextInput
                                aria-label={`SCVM MNGT IP ${idx + 1}`}
                                value={row.scvmMgmtIp}
                                isDisabled={hostsFileMode === "existing"}
                                onChange={(_event, value) => updateHost(idx, "scvmMgmtIp", value)}
                              />
                            </td>
                            <td>
                              <TextInput
                                aria-label={`호스트 PN IP ${idx + 1}`}
                                value={row.hostPnIp}
                                isDisabled={hostsFileMode === "existing"}
                                onChange={(_event, value) => updateHost(idx, "hostPnIp", value)}
                              />
                            </td>
                            <td>
                              <TextInput
                                aria-label={`SCVM PN IP ${idx + 1}`}
                                value={row.scvmPnIp}
                                isDisabled={hostsFileMode === "existing"}
                                onChange={(_event, value) => updateHost(idx, "scvmPnIp", value)}
                              />
                            </td>
                            <td>
                              <TextInput
                                aria-label={`SCVM CN IP ${idx + 1}`}
                                value={row.hostCnIp}
                                isDisabled={hostsFileMode === "existing"}
                                onChange={(_event, value) => updateHost(idx, "hostCnIp", value)}
                              />
                            </td>
                          </>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <Form className="ct-cloud-vm-wizard__section ct-cloud-vm-wizard__form-horizontal" isHorizontal>
                <FormGroup label="호스트명(CCVM)" isRequired fieldId="cloud-vm-hostname">
                  <TextInput
                    id="cloud-vm-hostname"
                    value={ccvmHostname}
                    isDisabled={hostsFileMode === "existing"}
                    onChange={(_event, value) => setCcvmHostname(value)}
                  />
                </FormGroup>
                <FormGroup label="관리 NIC IP" isRequired fieldId="cloud-vm-mgmt-ip">
                  <TextInput
                    id="cloud-vm-mgmt-ip"
                    value={mgmtIp}
                    placeholder="xxx.xxx.xxx.xxx/xx 형식으로 입력"
                    isDisabled={hostsFileMode === "existing"}
                    onChange={(_event, value) => setMgmtIp(value)}
                  />
                </FormGroup>
                <FormGroup label="관리 NIC Gateway" fieldId="cloud-vm-mgmt-gw">
                  <TextInput
                    id="cloud-vm-mgmt-gw"
                    value={mgmtGateway}
                    placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                    isDisabled={hostsFileMode === "existing"}
                    onChange={(_event, value) => setMgmtGateway(value)}
                  />
                </FormGroup>
                <FormGroup label="관리 NIC DNS" fieldId="cloud-vm-mgmt-dns">
                  <TextInput
                    id="cloud-vm-mgmt-dns"
                    value={mgmtDns}
                    placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                    isDisabled={hostsFileMode === "existing"}
                    onChange={(_event, value) => setMgmtDns(value)}
                  />
                </FormGroup>
                <FormGroup label="서비스 NIC IP" fieldId="cloud-vm-svc-ip">
                  <TextInput
                    id="cloud-vm-svc-ip"
                    value={svcIp}
                    placeholder="xxx.xxx.xxx.xxx/xx 형식으로 입력"
                    onChange={(_event, value) => setSvcIp(value)}
                    isDisabled={!svcEnabled}
                  />
                </FormGroup>
                <FormGroup label="서비스 NIC Gateway" fieldId="cloud-vm-svc-gw">
                  <TextInput
                    id="cloud-vm-svc-gw"
                    value={svcGateway}
                    placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                    onChange={(_event, value) => setSvcGateway(value)}
                    isDisabled={!svcEnabled}
                  />
                </FormGroup>
                <FormGroup label="서비스 NIC DNS" fieldId="cloud-vm-svc-dns">
                  <TextInput
                    id="cloud-vm-svc-dns"
                    value={svcDns}
                    placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                    onChange={(_event, value) => setSvcDns(value)}
                    isDisabled={!svcEnabled}
                  />
                </FormGroup>
              </Form>
            </div>
          </WizardStep>

          <WizardStep name="설정확인" id="cloud-vm-review">
            <div className="ct-cloud-vm-wizard__content">
              <Content>
                <Content component="p">
                  클라우드센터 VM의 배포를 위해 입력한 설정 정보는 다음과 같습니다.
                  입력한 정보를 수정하고자 하는 경우, 해당 탭으로 이동하여 정보를 수정하십시오.
                </Content>
                <Content component="p">모든 정보를 확인한 후 "배포"를 시작합니다.</Content>
              </Content>

              <div className="ct-cloud-vm-wizard__review-accordion">
                <div className="ct-cloud-vm-wizard__review-section">
                  <button
                    type="button"
                    className="ct-cloud-vm-wizard__review-header"
                    onClick={() => setReviewOpen((prev) => ({ ...prev, appliance: !prev.appliance }))}
                  >
                    <span>클라우드센터 VM 설정</span>
                    <span className={reviewOpen.appliance ? "ct-cloud-chevron ct-cloud-chevron--open" : "ct-cloud-chevron"}>
                      ▾
                    </span>
                  </button>
                  {reviewOpen.appliance && (
                    <div className="ct-cloud-vm-wizard__review-body">
                      <DescriptionList isCompact className="ct-cloud-vm-wizard__review-detail">
                        {isVmClusterType && (
                          <DescriptionListGroup>
                            <DescriptionListTerm>클러스터 민감도</DescriptionListTerm>
                            <DescriptionListDescription>{clusterSensitivity} 초</DescriptionListDescription>
                          </DescriptionListGroup>
                        )}
                        <DescriptionListGroup>
                          <DescriptionListTerm>CPU</DescriptionListTerm>
                          <DescriptionListDescription>{selectedResourceLabel(VM_CPU_OPTIONS, cpu)}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>Memory</DescriptionListTerm>
                          <DescriptionListDescription>{selectedResourceLabel(VM_MEMORY_OPTIONS, memory)}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>ROOT Disk Size</DescriptionListTerm>
                          <DescriptionListDescription>{ROOT_DISK}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>네트워크 구성</DescriptionListTerm>
                          <DescriptionListDescription>{networkConfigLabel}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>관리용 Bridge</DescriptionListTerm>
                          <DescriptionListDescription>
                            관리 네트워크 : {getOptionLabel(bridgeOptions, mgmtBridge)}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>서비스용 Bridge</DescriptionListTerm>
                          <DescriptionListDescription>
                            {svcEnabled ? getOptionLabel(bridgeOptions, svcBridge) : "N/A"}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                      </DescriptionList>
                    </div>
                  )}
                </div>

                <div className="ct-cloud-vm-wizard__review-section">
                  <button
                    type="button"
                    className="ct-cloud-vm-wizard__review-header"
                    onClick={() => setReviewOpen((prev) => ({ ...prev, additional: !prev.additional }))}
                  >
                    <span>클러스터 및 네트워크 정보</span>
                    <span className={reviewOpen.additional ? "ct-cloud-chevron ct-cloud-chevron--open" : "ct-cloud-chevron"}>
                      ▾
                    </span>
                  </button>
                  {reviewOpen.additional && (
                    <div className="ct-cloud-vm-wizard__review-body">
                      <DescriptionList isCompact className="ct-cloud-vm-wizard__review-detail">
                        <DescriptionListGroup>
                          <DescriptionListTerm>클러스터 구성 준비</DescriptionListTerm>
                          <DescriptionListDescription>
                            저장된 cluster.json 사용
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>클러스터 구성 프로파일</DescriptionListTerm>
                          <DescriptionListDescription>
                            <TextArea
                              aria-label="클러스터 구성 프로파일 미리보기"
                              readOnly
                              value={buildHostsPreview()}
                              rows={6}
                              className="ct-cloud-vm-wizard__review-textarea"
                            />
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>호스트명(CCVM)</DescriptionListTerm>
                          <DescriptionListDescription>{ccvmHostname}</DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>관리 NIC 정보</DescriptionListTerm>
                          <DescriptionListDescription>
                            IP Addr : {mgmtIp || "미입력"}
                            <br />
                            Gateway : {mgmtGateway || "미입력"}
                            <br />
                            DNS : {mgmtDns || "미입력"}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                        <DescriptionListGroup>
                          <DescriptionListTerm>서비스 NIC 정보</DescriptionListTerm>
                          <DescriptionListDescription>
                            IP Addr : {svcEnabled ? svcIp || "미입력" : "N/A"}
                            <br />
                            Gateway : {svcEnabled ? svcGateway || "미입력" : "N/A"}
                            <br />
                            DNS : {svcEnabled ? svcDns || "미입력" : "N/A"}
                          </DescriptionListDescription>
                        </DescriptionListGroup>
                      </DescriptionList>
                    </div>
                  )}
                </div>

              </div>
            </div>
          </WizardStep>

          <WizardStep name="구성" id="cloud-vm-deploy">
            <div className="ct-cloud-vm-wizard__content">
            <TaskProgress />
              <Content component="p" className="ct-cloud-vm-wizard__deploy-title">
                {deployPhase === "success"
                  ? "클라우드센터 가상머신 배포가 완료되었습니다."
                  : deployPhase === "error"
                    ? "클라우드센터 가상머신 배포 중 오류가 발생했습니다."
                    : "클라우드센터 가상머신 배포를 실행하고 있습니다."}
              </Content>
              {deployMessage && (
                <Alert
                  isInline
                  variant={deployPhase === "error" ? "danger" : deployPhase === "success" ? "success" : "info"}
                  title={deployMessage}
                />
              )}
              <div className="ct-cloud-vm-wizard__status-list">
                {cloudVmDeploySteps.map(({ id, label }) => {
                  const status = deployStepStates[id];

                  return (
                    <div key={id} className={wizardStatusRowClass(status)}>
                      <WizardStepStatusLabel status={status} ariaLabel={`${label} 진행 중`} />
                      <span className="ct-wizard-status-row__text">{label}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          </WizardStep>

          <WizardStep name="완료" id="cloud-vm-finish">
            <div className="ct-cloud-vm-wizard__content">
              <Content>
                <Content component="p">
                  클라우드센터 가상머신 배포를 완료했습니다. 다음의 작업을 수행해야 합니다.
                </Content>
                <Content component="ul">
                  <Content component="li">클라우드센터 구성하기</Content>
                  <Content component="li">클라우드센터 관리 페이지 접속</Content>
                  <Content component="li">ABLESTACK 클라우드 Zone 구성</Content>
                  <Content component="li">가상머신 생성 등의 서비스를 위한 각종 정책 준비</Content>
                </Content>
                <Content component="p">위 작업은 ABLESTACK 구성 마법사 및 클라우드센터 관리 페이지에서 진행합니다.</Content>
              </Content>
            </div>
          </WizardStep>
        </Wizard>
      </Modal>
      <Modal
        isOpen={showDeployConfirm}
        variant="small"
        aria-label="클라우드센터 가상머신 배포 진행 확인"
        onClose={() => setShowDeployConfirm(false)}
      >
        <ModalHeader title="클라우드센터 가상머신 배포 진행" />
        <ModalBody>
          <Content component="p">클라우드센터 가상머신 배포를 진행하시겠습니까?</Content>
        </ModalBody>
        <ModalFooter>
          <Button variant="primary" onClick={() => void startCloudVmDeploy()}>
            실행
          </Button>
          <Button variant="link" onClick={() => setShowDeployConfirm(false)}>
            아니요
          </Button>
        </ModalFooter>
      </Modal>
      <Modal
        isOpen={showCancelConfirm}
        variant="small"
        aria-label="클라우드센터 가상머신 배포 취소 확인"
        onClose={() => setShowCancelConfirm(false)}
      >
        <ModalHeader title="클라우드센터 가상머신 배포 취소" />
        <ModalBody>
          <Content component="p">
            클라우드센터 가상머신 배포를 취소하시겠습니까? 입력된 데이터는 초기화 됩니다.
          </Content>
        </ModalBody>
        <ModalFooter>
          <Button variant="primary" onClick={handleClose}>
            실행
          </Button>
          <Button variant="link" onClick={() => setShowCancelConfirm(false)}>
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
