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
  Radio,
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
  Tooltip,
} from "@patternfly/react-core";
import { InfoCircleIcon } from "@patternfly/react-icons";

import ValidationErrorModal from "../components/common/ValidationErrorModal";
import StorageDiskPreparation, {type DiskPreparationHandle} from "../components/common/StorageDiskPreparation";
import UnavailableStorageDisk from "../components/common/UnavailableStorageDisk";
import WizardStepStatusLabel, { wizardStatusRowClass } from "../components/common/WizardStepStatus";
import { fetchClusterConfigProfile } from "../services/api/cluster-config";
import { fetchNicInventory, fetchStorageVmDiskInventory, managementBridgeSelection, type InventorySelectOption } from "../services/api/inventory";
import { fetchCurrentHostname } from "../services/host";
import { selectionPrompt } from "../utils/selection";
import { VM_CPU_OPTIONS, VM_MEMORY_OPTIONS } from "./vm-compute-options";
import StorageBondSettingsModal, {
  BOND_MODE_LABELS, STORAGE_NETWORK_LABELS, defaultStorageBond, storageBondRequest, type StorageBondRole,
} from "./storage-vm-bond-settings";
import {
	fetchDeployRunJobs,
	startDeployRun,
	type DeployRunJob,
} from "../services/api/deploy-status";
import "./storage-vm-deploy-wizard.scss";
import {
  duplicateMessage,
  getIpFromCidr,
  isHostname,
  isIpv4,
  isIpv4Cidr,
  optionalIpv4,
  requireHostname,
  requireIpv4,
  requireIpv4Cidr,
} from "./validation";

type DiskMode = "rp" | "dp" | "lp";
type StorageTrafficMode = "np" | "npb" | "bn";
type HostsFileMode = "existing" | "new";
type InventoryLoadState = "idle" | "loading" | "success" | "error";

const STORAGE_TRAFFIC_MODES = {
  np: {
    id: "storage-vm-storage-passthrough",
    label: "NIC Passthrough 단일 네트워크 구성",
    description: "PN과 CN에 물리 NIC를 한 개씩 직접 연결",
  },
  npb: {
    id: "storage-vm-storage-passthrough-bonding",
    label: "NIC Passthrough 이중화 네트워크 구성",
    description: "PN과 CN에 물리 NIC를 두 개씩 직접 연결하고 네트워크별 이중화",
  },
  bn: {
    id: "storage-vm-storage-mode-bridge",
    label: "Bridge 네트워크 구성",
    description: "PN과 CN을 호스트의 브리지에 연결",
  },
};

interface SelectOption {
  value: string;
  label: string;
  isDisabled?: boolean;
  disabledReason?: string;
}

interface ClusterHostRow {
  hostName: string;
  hostIp: string;
  scvmMgmtIp: string;
  hostPnIp: string;
  scvmPnIp: string;
  scvmCnIp: string;
}

interface StorageVmDeployWizardModalProps {
  isOpen: boolean;
  missingOnly?: boolean;
  joinExistingCluster?: boolean;
  restoreUnavailable?: boolean;
  usesExistingCenter?: boolean;
  onClose: () => void;
}

const DEFAULT_HOSTS: ClusterHostRow[] = [
  {
    hostName: "",
    hostIp: "",
    scvmMgmtIp: "",
    hostPnIp: "",
    scvmPnIp: "",
    scvmCnIp: "",
  },
];

const ROOT_DISK = "150 GiB (THIN Provisioning)";
const DEFAULT_CPU = "8";
const DEFAULT_MEMORY = "16";

const EMPTY_BRIDGE_OPTIONS: InventorySelectOption[] = [
  { value: "", label: selectionPrompt("Bridge") },
];

const withCidr = (ip: string, cidr: string) =>
  ip && cidr && !ip.includes("/") ? `${ip}/${cidr}` : ip;

const requireIpv4OrCidr = (value: string, label: string) => {
  if (!value.trim()) return `${label}를 입력해주세요.`;
  return isIpv4(value) || isIpv4Cidr(value) ? "" : `${label} 형식을 확인해주세요.`;
};

export default function StorageVmDeployWizardModal({
  isOpen,
  missingOnly = false,
  joinExistingCluster = false,
  restoreUnavailable = false,
  usesExistingCenter = false,
  onClose,
}: StorageVmDeployWizardModalProps) {
  const [cpu, setCpu] = React.useState(DEFAULT_CPU);
  const [memory, setMemory] = React.useState(DEFAULT_MEMORY);
  const [diskMode, setDiskMode] = React.useState<DiskMode>("rp");
  const [allowLun, setAllowLun] = React.useState(false);
  const [selectedDisks, setSelectedDisks] = React.useState<string[]>([]);
  const [raidDiskOptions, setRaidDiskOptions] = React.useState<SelectOption[]>([]);
  const [physicalDiskOptions, setPhysicalDiskOptions] = React.useState<SelectOption[]>([]);
  const [lunDiskOptions, setLunDiskOptions] = React.useState<SelectOption[]>([]);
  const [diskLoadState, setDiskLoadState] = React.useState<InventoryLoadState>("idle");
  const [diskLoadError, setDiskLoadError] = React.useState("");
  const [diskInventoryRevision, setDiskInventoryRevision] = React.useState(0);
  const [diskPreparationPassed, setDiskPreparationPassed] = React.useState(false);
  const [activeStepId, setActiveStepId] = React.useState("storage-vm-overview");
  const [diskPreparationStatus, setDiskPreparationStatus] = React.useState({busy:false,canInitialize:false});
  const diskPreparation = React.useRef<DiskPreparationHandle>(null);
  const diskPreparationNext = React.useRef<(() => void) | null>(null);
  const onDiskPreparationStatus = React.useCallback((value:{busy:boolean;canInitialize:boolean})=>setDiskPreparationStatus(value),[]);
  const continueAfterDiskPreparation = React.useCallback(()=>{
    setDiskPreparationPassed(true);
    setDiskPreparationStatus({busy:false,canInitialize:false});
    setSelectedDisks([]);
    setDiskInventoryRevision(value=>value+1);
    window.setTimeout(()=>diskPreparationNext.current?.(),0);
  },[]);
  const [mgmtBridge, setMgmtBridge] = React.useState("");
  const [storageTrafficMode, setStorageTrafficMode] = React.useState<StorageTrafficMode>("np");
  const [storageNic1, setStorageNic1] = React.useState("");
  const [storageNic2, setStorageNic2] = React.useState("");
  const [replicaNic1, setReplicaNic1] = React.useState("");
  const [replicaNic2, setReplicaNic2] = React.useState("");
  const [storageBonds, setStorageBonds] = React.useState(() => ({ pn: defaultStorageBond("pn"), cn: defaultStorageBond("cn") }));
  const [editingBond, setEditingBond] = React.useState<StorageBondRole | null>(null);
  const [storageBridge, setStorageBridge] = React.useState("");
  const [replicaBridge, setReplicaBridge] = React.useState("");
  const [bridgeOptions, setBridgeOptions] = React.useState<InventorySelectOption[]>(EMPTY_BRIDGE_OPTIONS);
  const [nicOptions, setNicOptions] = React.useState<InventorySelectOption[]>([]);
  const [nicLoadState, setNicLoadState] = React.useState<InventoryLoadState>("idle");
  const [nicLoadError, setNicLoadError] = React.useState("");
  const hostsFileMode: HostsFileMode = "existing";
  const [hostCount, setHostCount] = React.useState(3);
  const [hosts, setHosts] = React.useState<ClusterHostRow[]>(DEFAULT_HOSTS);
  const [currentHostname, setCurrentHostname] = React.useState("");
  const [clusterConfigLoadError, setClusterConfigLoadError] = React.useState("");
  const [clusterConfigLoaded, setClusterConfigLoaded] = React.useState(false);
	const [isAdditionalHost, setIsAdditionalHost] = React.useState(false);

  const [scvmHostname, setScvmHostname] = React.useState("");
  const [mgmtIp, setMgmtIp] = React.useState(""); // 10.10.1.11/16
  const [mgmtGateway, setMgmtGateway] = React.useState("");
  const [mgmtDns, setMgmtDns] = React.useState("");
  const [storageIp, setStorageIp] = React.useState(""); // 100.100.1.11/24
  const [replicaIp, setReplicaIp] = React.useState(""); // 100.200.1.11/24
  const [ccvmMgmtIp, setCcvmMgmtIp] = React.useState("");

  const [reviewOpen, setReviewOpen] = React.useState({
    device: true,
    additional: true,
  });
  const [disableNav, setDisableNav] = React.useState(false);
  const [showDeployConfirm, setShowDeployConfirm] = React.useState(false);
  const [showCancelConfirm, setShowCancelConfirm] = React.useState(false);
  const [isDeployStarted, setIsDeployStarted] = React.useState(false);
  const [isDeployFinished, setIsDeployFinished] = React.useState(false);
	const [deployJob, setDeployJob] = React.useState<DeployRunJob | null>(null);
	const [deployJobId, setDeployJobId] = React.useState("");
	const [deployError, setDeployError] = React.useState("");
  const [validationMessage, setValidationMessage] = React.useState("");
  const deployNextStepRef = React.useRef<(() => void) | null>(null);

  const applyCurrentHostname = React.useCallback((hostname: string) => {
    if (!hostname) return;
    setCurrentHostname(hostname);
  }, []);

  const resetState = React.useCallback(() => {
    setCpu(DEFAULT_CPU);
    setMemory(DEFAULT_MEMORY);
    setDiskMode("rp");
    setSelectedDisks([]);
    setRaidDiskOptions([]);
    setPhysicalDiskOptions([]);
    setLunDiskOptions([]);
    setDiskLoadState("idle");
    setDiskLoadError("");
    setDiskPreparationPassed(false);
    setDiskPreparationStatus({busy:false,canInitialize:false});
    setActiveStepId("storage-vm-overview");
    setMgmtBridge("");
    setStorageTrafficMode("np");
    setStorageNic1("");
    setStorageNic2("");
    setReplicaNic1("");
    setReplicaNic2("");
    setStorageBonds({ pn: defaultStorageBond("pn"), cn: defaultStorageBond("cn") });
    setEditingBond(null);
    setStorageBridge("");
    setReplicaBridge("");
    setBridgeOptions(EMPTY_BRIDGE_OPTIONS);
    setNicOptions([]);
    setNicLoadState("idle");
    setNicLoadError("");
    setHostCount(3);
    setHosts(DEFAULT_HOSTS);
    setCurrentHostname("");
    setClusterConfigLoadError("");
    setClusterConfigLoaded(false);
	setIsAdditionalHost(false);
    setScvmHostname("");
    setMgmtIp(""); // 10.10.1.11/16
    setMgmtGateway("");
    setMgmtDns("");
    setStorageIp(""); // 100.100.1.11/24
    setReplicaIp(""); // 100.200.1.11/24
    setCcvmMgmtIp("");
    setReviewOpen({ device: true, additional: true });
    setDisableNav(false);
    setShowDeployConfirm(false);
    setShowCancelConfirm(false);
    setIsDeployStarted(false);
    setIsDeployFinished(false);
	setDeployJob(null);
	setDeployJobId("");
	setDeployError("");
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
    if (diskPreparationStatus.busy) return;
    if (isDeployFinished) {
      handleClose();
      return;
    }
    setShowCancelConfirm(true);
  };

  React.useEffect(() => {
    if (!isOpen) return;

    setSelectedDisks([]);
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
        setNicOptions(inventory.passthroughNics);
        setNicLoadState("success");
      })
      .catch((error) => {
        if (!isActive) return;
        setBridgeOptions(EMPTY_BRIDGE_OPTIONS);
        setNicOptions([]);
        setMgmtBridge("");
        setStorageBridge("");
        setReplicaBridge("");
        setStorageNic1("");
        setStorageNic2("");
        setReplicaNic1("");
        setReplicaNic2("");
        setNicLoadState("error");
        setNicLoadError(error instanceof Error ? error.message : "NIC 목록을 불러오지 못했습니다.");
      });

    return () => {
      isActive = false;
    };
  }, [isOpen]);

  React.useEffect(() => {
    if (!isOpen) return;

    let isActive = true;

    setDiskLoadState("loading");
    setDiskLoadError("");

    fetchStorageVmDiskInventory()
      .then((inventory) => {
        if (!isActive) return;

        setRaidDiskOptions(inventory.raidDisks);
        setPhysicalDiskOptions(inventory.physicalDisks);
        setAllowLun(inventory.lunPassthroughEnabled);
        setLunDiskOptions(inventory.lunDisks);
        setSelectedDisks((prev) => {
          const currentOptions = (diskMode === "rp" ? inventory.raidDisks : diskMode === "dp" ? inventory.physicalDisks : inventory.lunDisks)
            .filter((option) => !option.isDisabled);
          const validSelection = prev.filter((disk) => currentOptions.some((option) => option.value === disk));

          return validSelection;
        });
        setDiskLoadState("success");
      })
      .catch((error) => {
        if (!isActive) return;
        setRaidDiskOptions([]);
        setPhysicalDiskOptions([]);
        setLunDiskOptions([]);
        setSelectedDisks([]);
        setDiskLoadState("error");
        setDiskLoadError(error instanceof Error ? error.message : "디스크 목록을 불러오지 못했습니다.");
      });

    return () => {
      isActive = false;
    };
  }, [diskMode, isOpen, diskInventoryRevision]);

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
            scvmCnIp: host.scvmCn,
          }))
          .filter((host) => host.hostName || host.hostIp);

        if (profileHosts.length > 0) {
          setHosts(profileHosts);
          setHostCount(Math.max(3, profileHosts.length));
        }
        const currentProfileHost = profile.hosts.find((host) => host.hostname === currentHostname)
          ?? (missingOnly ? undefined : profile.hosts[0]);
        if (missingOnly && currentHostname && !currentProfileHost) {
          setClusterConfigLoadError("클러스터 구성 파일에서 현재 호스트를 찾을 수 없습니다.");
          return;
        }
        if (currentProfileHost) {
          setScvmHostname(`scvm${currentProfileHost.index || "1"}`);
          setMgmtIp(withCidr(currentProfileHost.scvmMngt, profile.managementCidr));
          setStorageIp(currentProfileHost.scvm);
          setReplicaIp(currentProfileHost.scvmCn);
        }
        if (profile.managementGateway) setMgmtGateway(profile.managementGateway);
        if (profile.managementDns) setMgmtDns(profile.managementDns);
        if (profile.ccvmIp) {
          setCcvmMgmtIp(profile.ccvmIp);
        }
		const latestHost = profile.hosts[profile.hosts.length - 1];
		setIsAdditionalHost(
			profile.hostType.toLowerCase() === "add"
			&& Boolean(currentProfileHost?.hostname)
			&& currentProfileHost?.hostname === latestHost?.hostname
		);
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
  }, [currentHostname, hostsFileMode, isOpen, missingOnly]);

  const updateHost = (index: number, key: keyof ClusterHostRow, value: string) => {
    setHosts((prev) => prev.map((host, hostIndex) => (
      hostIndex === index ? { ...host, [key]: value } : host
    )));
  };

  const getOptionLabel = (options: InventorySelectOption[], value: string) => {
    const option = options.find((item) => item.value === value);
    if (!option?.summary) return option?.label || value || "미입력";
    const { name, pci, state, speed, details } = option.summary;
    return `${name} (${[pci, state, speed, details].filter(Boolean).join(" · ")})`;
  };

  const currentDiskOptions = diskMode === "rp" ? raidDiskOptions : diskMode === "dp" ? physicalDiskOptions : lunDiskOptions;
  const diskModeLabel = diskMode === "rp" ? "PCI Passthrough" : diskMode === "dp" ? "Disk Passthrough" : "LUN Passthrough";
  const storageTrafficModeLabel = STORAGE_TRAFFIC_MODES[storageTrafficMode].label;

  const selectedDiskLabels = selectedDisks
    .map((diskValue) => currentDiskOptions.find((disk) => disk.value === diskValue)?.label || diskValue)
    .filter(Boolean);

  const handleDiskModeChange = (nextMode: DiskMode) => {
    if (nextMode === diskMode) return;
    setDiskMode(nextMode);
    setSelectedDisks([]);
  };

  const toggleSelectedDisk = (diskValue: string, checked: boolean) => {
    if (!currentDiskOptions.some((option) => option.value === diskValue && !option.isDisabled)) return;
    setSelectedDisks((prev) =>
      checked ? [...prev, diskValue] : prev.filter((value) => value !== diskValue)
    );
  };

  const handleStorageTrafficModeChange = (nextMode: StorageTrafficMode) => {
    setStorageTrafficMode(nextMode);
    setStorageNic1("");
    setStorageNic2("");
    setReplicaNic1("");
    setReplicaNic2("");
    setStorageBonds({ pn: defaultStorageBond("pn"), cn: defaultStorageBond("cn") });
    setStorageBridge("");
    setReplicaBridge("");
  };

  const bonding = storageTrafficMode === "npb";
  const pnIpLabel = `${STORAGE_NETWORK_LABELS.pn} ${bonding ? "본드" : "NIC"} IP`;
  const cnIpLabel = `${STORAGE_NETWORK_LABELS.cn} ${bonding ? "본드" : "NIC"} IP`;
  const selectableNics = bonding
    ? nicOptions.filter(({ value }) => /^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$/i.test(value))
    : nicOptions;
  const selectedBondNics = { pn: [storageNic1, storageNic2], cn: [replicaNic1, replicaNic2] };

  const renderStorageNetwork = (role: StorageBondRole) => {
    const isServer = role === "pn";
    const label = STORAGE_NETWORK_LABELS[role];
    const prefix = isServer ? "storage-vm-storage" : "storage-vm-replica";
    const [first, second] = selectedBondNics[role];
    const setFirst = isServer ? setStorageNic1 : setReplicaNic1;
    const setSecond = isServer ? setStorageNic2 : setReplicaNic2;
    const changeNic = (previous: string, value: string, setter: (value: string) => void) => {
      setter(value);
      if (previous && value !== previous && storageBonds[role].primary === previous) {
        setStorageBonds((bonds) => ({ ...bonds, [role]: { ...bonds[role], primary: "" } }));
      }
    };

    return <FormGroup label={label} isRequired fieldId={`${prefix}-${storageTrafficMode === "bn" ? "bridge" : "nic1"}`}>
      <div className={bonding ? "ct-storage-vm-wizard__bond-row" : undefined}>
        <div className="ct-storage-vm-wizard__stacked-selects">
          {storageTrafficMode === "bn" ? (
            <NicSelect id={`${prefix}-bridge`} value={isServer ? storageBridge : replicaBridge}
              onChange={isServer ? setStorageBridge : setReplicaBridge} options={bridgeOptions}
              placeholder={selectionPrompt(`${label} Bridge`)} showCompactSummary />
          ) : <>
            <NicSelect id={`${prefix}-nic1`} value={first} onChange={(value) => changeNic(first, value, setFirst)}
              options={selectableNics} placeholder={selectionPrompt(`${label} NIC${bonding ? " 1번" : ""}`)} showCompactSummary />
            {bonding && <NicSelect id={`${prefix}-nic2`} value={second}
              onChange={(value) => changeNic(second, value, setSecond)}
              options={selectableNics} placeholder={selectionPrompt(`${label} NIC 2번`)} showCompactSummary />}
          </>}
        </div>
        {bonding && <div className="ct-storage-vm-wizard__bond-actions">
          <Button variant="secondary" aria-label={`${label} 본딩 설정`}
            isDisabled={!first || !second || first === second} onClick={() => setEditingBond(role)}>
            본딩 설정
          </Button>
          <span>{storageBonds[role].name} · {BOND_MODE_LABELS[storageBonds[role].mode]}</span>
        </div>}
      </div>
    </FormGroup>;
  };

  const buildHostsPreview = () => {
    const lines: string[] = [];
    if (!usesExistingCenter) lines.push(`${ccvmMgmtIp} ccvm-mngt ccvm`);
    hosts.slice(0, hostCount).forEach((row, index) => {
      const hostIndex = index + 1;
      lines.push(`${row.hostIp}\t${row.hostName}${row.hostName === currentHostname ? "\tablecube" : ""}`);
      lines.push(`${row.scvmMgmtIp}\tscvm${hostIndex}-mngt${row.hostName === currentHostname ? "\tscvm-mngt" : ""}`);
      lines.push(`${row.hostPnIp}\tpn-ablecube${hostIndex}${row.hostName === currentHostname ? "\tpn-ablecube" : ""}`);
      lines.push(`${row.scvmPnIp}\tscvm${hostIndex}${row.hostName === currentHostname ? "\tscvm" : ""}`);
      lines.push(`${row.scvmCnIp}\tcn-scvm${hostIndex}${row.hostName === currentHostname ? "\tcn-scvm" : ""}`);
    });
    return lines.join("\n");
  };

  const buildManagementTrafficReview = () => `관리용 : ${getOptionLabel(bridgeOptions, mgmtBridge)}`;

  const buildStorageTrafficReview = () => {
    if (storageTrafficMode === "bn") {
      return [
        `${STORAGE_NETWORK_LABELS.pn} Bridge : ${getOptionLabel(bridgeOptions, storageBridge)}`,
        `${STORAGE_NETWORK_LABELS.cn} Bridge : ${getOptionLabel(bridgeOptions, replicaBridge)}`,
      ];
    }
    if (storageTrafficMode === "npb") {
      return [
        `${STORAGE_NETWORK_LABELS.pn} NIC 1번 : ${getOptionLabel(nicOptions, storageNic1)}`,
        `${STORAGE_NETWORK_LABELS.pn} NIC 2번 : ${getOptionLabel(nicOptions, storageNic2)}`,
        `${STORAGE_NETWORK_LABELS.pn} 본드 · ${storageBonds.pn.name} · ${BOND_MODE_LABELS[storageBonds.pn.mode]} · MTU ${storageBonds.pn.mtu}`,
        `${STORAGE_NETWORK_LABELS.cn} NIC 1번 : ${getOptionLabel(nicOptions, replicaNic1)}`,
        `${STORAGE_NETWORK_LABELS.cn} NIC 2번 : ${getOptionLabel(nicOptions, replicaNic2)}`,
        `${STORAGE_NETWORK_LABELS.cn} 본드 · ${storageBonds.cn.name} · ${BOND_MODE_LABELS[storageBonds.cn.mode]} · MTU ${storageBonds.cn.mtu}`,
      ];
    }
    return [
      `${STORAGE_NETWORK_LABELS.pn} NIC : ${getOptionLabel(nicOptions, storageNic1)}`,
      `${STORAGE_NETWORK_LABELS.cn} NIC : ${getOptionLabel(nicOptions, replicaNic1)}`,
    ];
  };

  const validateStorageVmDeploy = () => {
    if (missingOnly && !currentHostname) return "현재 호스트 이름을 확인하지 못했습니다.";
    if (missingOnly && !clusterConfigLoaded && !clusterConfigLoadError) return "현재 호스트의 네트워크 설정을 확인하고 있습니다.";
    if (!cpu) return "CPU를 입력해주세요.";
    if (!memory) return "Memory를 입력해주세요.";
    if (diskLoadState === "error") return `디스크 정보를 확인해주세요. ${diskLoadError}`;
    if (selectedDisks.length === 0) return "디스크를 입력해주세요.";
    if (selectedDisks.some((value) => !currentDiskOptions.some((option) => option.value === value && !option.isDisabled))) {
      return "선택할 수 있는 디스크를 다시 확인해주세요.";
    }
    if (nicLoadState === "error") return `NIC 정보를 확인해주세요. ${nicLoadError}`;
    if (!mgmtBridge) return "관리 NIC용 Bridge를 입력해주세요.";

    if (storageTrafficMode === "bn") {
      if (!storageBridge) return `${STORAGE_NETWORK_LABELS.pn} Bridge를 선택해 주세요.`;
      if (!replicaBridge) return `${STORAGE_NETWORK_LABELS.cn} Bridge를 선택해 주세요.`;
      if (storageBridge === replicaBridge) return `${storageTrafficModeLabel}에서는 PN과 CN에 서로 다른 브리지를 선택해 주세요.`;
    } else if (storageTrafficMode === "npb") {
      if (!storageNic1) return `${STORAGE_NETWORK_LABELS.pn} NIC 1번을 선택해 주세요.`;
      if (!storageNic2) return `${STORAGE_NETWORK_LABELS.pn} NIC 2번을 선택해 주세요.`;
      if (!replicaNic1) return `${STORAGE_NETWORK_LABELS.cn} NIC 1번을 선택해 주세요.`;
      if (!replicaNic2) return `${STORAGE_NETWORK_LABELS.cn} NIC 2번을 선택해 주세요.`;
      const duplicateNic = duplicateMessage(
        [storageNic1, storageNic2, replicaNic1, replicaNic2],
        `${storageTrafficModeLabel}에서는 서로 다른 물리 NIC 네 개를 선택해 주세요.`
      );
      if (duplicateNic) return duplicateNic;
      if ([storageNic1, storageNic2, replicaNic1, replicaNic2].some((value) =>
        !selectableNics.some((option) => option.value === value))) return "선택한 물리 NIC 네 개를 다시 확인해 주세요.";
    } else {
      if (!storageNic1) return `${STORAGE_NETWORK_LABELS.pn} NIC를 선택해 주세요.`;
      if (!replicaNic1) return `${STORAGE_NETWORK_LABELS.cn} NIC를 선택해 주세요.`;
      if (storageNic1 === replicaNic1) return `${storageTrafficModeLabel}에서는 PN과 CN에 서로 다른 물리 NIC를 선택해 주세요.`;
    }
    if (hostsFileMode === "existing" && clusterConfigLoadError) {
      return `cluster.json 정보를 확인해주세요. ${clusterConfigLoadError}`;
    }

    for (let index = 0; index < hostCount; index += 1) {
      const row = hosts[index];
      if (!row) return "클러스터 구성 프로파일 정보를 확인해 주세요.";
      const hostLabel = `${index + 1}번 호스트`;
      if (!row.hostName || !row.hostIp || !row.scvmMgmtIp || !row.hostPnIp || !row.scvmPnIp || !row.scvmCnIp) {
        return "클러스터 구성 프로파일 정보를 확인해 주세요.";
      }
      if (!isHostname(row.hostName)) return `${hostLabel} 호스트명 입력 형식을 확인해주세요.`;
      if (!isIpv4(row.hostIp)) return `${hostLabel} 호스트 IP 형식을 확인해주세요.`;
      if (!isIpv4(row.scvmMgmtIp)) return `${hostLabel} SCVM MNGT IP 형식을 확인해주세요.`;
      if (!isIpv4(row.hostPnIp)) return `${hostLabel} 호스트 PN IP 형식을 확인해주세요.`;
      if (!isIpv4(row.scvmPnIp)) return `${hostLabel} SCVM PN IP 형식을 확인해주세요.`;
      if (!isIpv4(row.scvmCnIp)) return `${hostLabel} SCVM CN IP 형식을 확인해주세요.`;
    }

    const hostNameMessage = requireHostname(scvmHostname);
    if (hostNameMessage) return hostNameMessage;
    const mgmtIpMessage = hostsFileMode === "existing"
      ? requireIpv4OrCidr(mgmtIp, "관리 NIC IP")
      : requireIpv4Cidr(mgmtIp, "관리 NIC IP");
    if (mgmtIpMessage) return mgmtIpMessage;
    const mgmtGatewayMessage = optionalIpv4(mgmtGateway, "관리 NIC Gateway");
    if (mgmtGatewayMessage) return mgmtGatewayMessage;
    const mgmtDnsMessage = optionalIpv4(mgmtDns, "관리 NIC DNS");
    if (mgmtDnsMessage) return mgmtDnsMessage;
    const storageIpMessage = hostsFileMode === "existing"
      ? requireIpv4OrCidr(storageIp, pnIpLabel)
      : requireIpv4Cidr(storageIp, pnIpLabel);
    if (storageIpMessage) return storageIpMessage;
    const replicaIpMessage = hostsFileMode === "existing"
      ? requireIpv4OrCidr(replicaIp, cnIpLabel)
      : requireIpv4Cidr(replicaIp, cnIpLabel);
    if (replicaIpMessage) return replicaIpMessage;
    const ccvmIpMessage = usesExistingCenter ? "" : requireIpv4(ccvmMgmtIp, "CCVM 관리 IP");
    if (ccvmIpMessage) return ccvmIpMessage;

    const duplicateProfileIpMessage = duplicateMessage(
      hosts.slice(0, hostCount).flatMap((row) => [
        row.hostIp,
        row.scvmMgmtIp,
        row.hostPnIp,
        row.scvmPnIp,
        row.scvmCnIp,
      ]),
      "클러스터 구성 프로파일에 중복된 IP가 존재합니다."
    );
    if (duplicateProfileIpMessage) return duplicateProfileIpMessage;
    const duplicateVmIpMessage = duplicateMessage(
      [getIpFromCidr(mgmtIp), getIpFromCidr(storageIp), getIpFromCidr(replicaIp), usesExistingCenter ? "" : ccvmMgmtIp],
      "가상머신 네트워크 정보에 중복된 IP가 존재합니다."
    );
    if (duplicateVmIpMessage) return duplicateVmIpMessage;

    return "";
  };

	const buildSCVMDeployPayload = () => {
		const hostKey = currentHostname || scvmHostname;
		const xmlRequest = {
			cpu: Number(cpu),
			memory: Number(memory),
			...(diskMode === "rp" ? { disk_type: "raid_passthrough", raid_passthrough_list: selectedDisks }
				: diskMode === "dp" ? { disk_type: "disk_passthrough", disk_passthrough_list: selectedDisks }
				: { disk_type: "lun_passthrough", lun_passthrough_list: selectedDisks }),
			management_network_bridge: mgmtBridge,
			storage_traffic_network_type: storageTrafficMode === "np"
				? "nic_passthrough"
				: storageTrafficMode === "npb"
					? "nic_passthrough_bonding"
					: "bridge",
			...(storageTrafficMode === "np" ? {
				server_nic_passthrough: storageNic1,
				replication_nic_passthrough: replicaNic1,
			} : {}),
			...(storageTrafficMode === "npb" ? {
				server_nic_passthrough_bonding_list: [storageNic1, storageNic2],
				replication_nic_passthrough_bonding_list: [replicaNic1, replicaNic2],
				storage_bonds: { pn: storageBondRequest(storageBonds.pn), cn: storageBondRequest(storageBonds.cn) },
			} : {}),
			...(storageTrafficMode === "bn" ? {
				server_network_bridge: storageBridge,
				replication_network_bridge: replicaBridge,
			} : {}),
		};

		return {
			mode: "partial",
			only: ["scvm_prepare"],
			target_hostnames: [hostKey],
			join_existing_scvm_cluster: isAdditionalHost || joinExistingCluster,
			update_system_profile: !isAdditionalHost && !missingOnly,
			...(missingOnly ? { scvm_missing_only: true } : {}),
			scvm_by_host: { [hostKey]: xmlRequest },
			...(missingOnly ? {} : { scvm_cloudinit_by_host: { [hostKey]: {
				hostname: scvmHostname, mgmt_ip: mgmtIp, mgmt_gw: mgmtGateway, dns: mgmtDns,
				pn_ip: storageIp, cn_ip: replicaIp,
			} } }),
		};
	};

	const executeDeploy = async () => {
    const errorMessage = validateStorageVmDeploy();
    if (errorMessage) {
      setValidationMessage(errorMessage);
      setShowDeployConfirm(false);
      return;
    }

    setValidationMessage("");
    setShowDeployConfirm(false);
    setIsDeployStarted(true);
	setIsDeployFinished(false);
	setDeployError("");
	setDeployJob(null);
	setDeployJobId("");
	deployNextStepRef.current?.();

	try {
		const job = await startDeployRun(buildSCVMDeployPayload());
		setDeployJob(job);
		setDeployJobId(job.jobId);
		if (job.status === "succeeded") setIsDeployFinished(true);
		if (job.status === "failed" || job.status === "cancelled") setDeployError(job.message || "SCVM 배포 Job이 중단되었습니다.");
	} catch (error) {
		setDeployError(error instanceof Error ? error.message : String(error));
	}
  };

	React.useEffect(() => {
		if (!deployJobId || isDeployFinished || deployError) return undefined;
		let disposed = false;
		const timer = window.setInterval(() => {
			fetchDeployRunJobs().then((jobs) => {
				if (disposed) return;
				const job = jobs.find((item) => item.jobId === deployJobId);
				if (!job) return;
				setDeployJob(job);
				if (job.status === "succeeded") setIsDeployFinished(true);
				if (job.status === "failed" || job.status === "cancelled") setDeployError(job.message || "SCVM 배포 Job이 중단되었습니다.");
			}).catch((error) => {
				if (!disposed) setDeployError(error instanceof Error ? error.message : String(error));
			});
		}, 2000);
		return () => {
			disposed = true;
			window.clearInterval(timer);
		};
	}, [deployError, deployJobId, isDeployFinished]);

  const deployPhases = [
    { id: "initialize", label: missingOnly ? "현재 호스트의 VM 등록 여부 확인" : "스토리지센터 가상머신 초기화 작업" },
    { id: "cloudinit", label: "Cloud-init ISO 파일 생성" },
    { id: "configure", label: "스토리지센터 가상머신 구성" },
    { id: "deploy", label: "스토리지센터 가상머신 배포" },
  ];
  const deployStep = deployJob?.steps.find((step) => step.name === "scvm_prepare");
  const activeDeployPhase = Math.max(0, deployPhases.findIndex(({ id }) => id === deployStep?.phase));
  const deployPhaseStatus = (index: number) => {
    if (isDeployFinished || deployStep?.status === "succeeded" || index < activeDeployPhase) return "succeeded";
    if (index > activeDeployPhase) return "pending";
    if (deployError || deployStep?.status === "failed" || deployStep?.status === "cancelled") return "failed";
    return deployStep?.status === "running" ? "running" : "pending";
  };
  const deploySummary = isDeployFinished || deployStep?.status === "succeeded"
    ? "스토리지센터 가상머신 배포를 완료했습니다."
    : deployError || deployStep?.status === "failed" || deployStep?.status === "cancelled"
      ? `스토리지센터 가상머신 배포가 ${activeDeployPhase + 1}단계에서 중단되었습니다.`
      : deployStep?.status === "running"
        ? `스토리지센터 가상머신을 배포 중입니다. 전체 ${deployPhases.length}단계 중 ${activeDeployPhase + 1}단계 진행 중입니다.`
        : "스토리지센터 가상머신 배포를 준비하고 있습니다.";

  const wizardFooter = (
    activeStep: any,
    goToNextStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>,
    goToPrevStep: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>,
    close: (event?: React.MouseEvent<HTMLButtonElement>) => void | Promise<void>
  ) => {
    if (!activeStep) return null;
    if (String(activeStep.id) === "storage-vm-disk-initialize") {
      diskPreparationNext.current = goToNextStep;
      return <div className="ct-storage-vm-wizard__footer">
        <Button variant="danger" isDisabled={!diskPreparationStatus.canInitialize} onClick={()=>diskPreparation.current?.confirm()}>선택한 디스크 초기화</Button>
        <Button variant="secondary" isDisabled={diskPreparationStatus.busy} onClick={continueAfterDiskPreparation}>건너뛰기</Button>
        <Button variant="secondary" isDisabled={diskPreparationStatus.busy} onClick={goToPrevStep}>이전</Button>
        <Button variant="link" isDisabled={diskPreparationStatus.busy} onClick={requestClose}>취소</Button>
      </div>;
    }
    const stepId = String(activeStep.id);
    const isFirst = stepId === "storage-vm-overview";
    const isReview = stepId === "storage-vm-review";
    const isFinish = stepId === "storage-vm-finish";
    const isDeploy = stepId === "storage-vm-deploy";
    return (
      <div className="ct-storage-vm-wizard__footer">
        {!isFinish && (
          <Button
            variant="primary"
            onClick={() => {
              if (isReview) {
                deployNextStepRef.current = goToNextStep;
                setShowDeployConfirm(true);
                return;
              }
              if (isDeploy) {
				if (!isDeployFinished) return;
                goToNextStep();
                return;
              }
              goToNextStep();
            }}
          >
            {isReview ? "구성" : isDeploy ? "완료" : "다음"}
          </Button>
        )}
        {!isFirst && !isFinish && (
          <Button variant="secondary" onClick={goToPrevStep}>
            이전
          </Button>
        )}
        {!isFinish && (
          <Button
            variant="link"
            onClick={() => {
              if (isDeploy) {
                close();
                return;
              }
              setShowCancelConfirm(true);
            }}
          >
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
      // onClose={handleClose}
      variant="large"
      aria-label="스토리지센터 가상머신 배포 마법사"
      className="ct-storage-vm-wizard__modal"
    >
      <Wizard
        onClose={requestClose}
        onSave={handleClose}
        width="100%"
        navAriaLabel="스토리지센터 가상머신 배포 단계"
        isVisitRequired
        className={[
          "ct-storage-vm-wizard",
          disableNav || diskPreparationStatus.busy ? "ct-storage-vm-wizard--nav-locked" : "",
          isDeployStarted ? "ct-wizard--execution-visible" : "",
          isDeployFinished ? "ct-wizard--complete-visible" : "",
        ].join(" ")}
        footer={wizardFooter}
        onStepChange={(_event, currentStep) => {
          const stepId = String(currentStep.id);
          setActiveStepId(stepId);
          setDisableNav(stepId === "storage-vm-finish");
        }}
        header={
          <div className="ct-storage-vm-wizard__header">
            <div>
              <Title headingLevel="h1" size="2xl" className="ct-storage-vm-wizard__title">
                ABLESTACK 스토리지센터 가상머신 배포 마법사
              </Title>
              <Content className="ct-storage-vm-wizard__subtitle">
                <Content component="p">
                  {missingOnly
                    ? "현재 호스트에 새 스토리지센터 VM을 배포합니다."
                    : "현재 호스트에 ABLESTACK 스토리지센터 클러스터를 구성하기 위해 스토리지 가상머신 배포를 단계별로 실행합니다."}
                </Content>
              </Content>
            </div>
            <button
              type="button"
              className="ct-storage-vm-wizard__close"
              aria-label="Close"
              onClick={requestClose}
            >
              ×
            </button>
          </div>
        }
      >
        <WizardStep name="개요" id="storage-vm-overview">
          <div className="ct-storage-vm-wizard__content">
            {restoreUnavailable && <Alert isInline variant="info" title="복구에 필요한 VM 설정 또는 시스템 디스크를 찾을 수 없어 새 VM 배포로 진행합니다." />}
            <Content>
              <Content component="p">
                현재 호스트에 스토리지 가상머신을 배포하려면 다음 정보가 필요합니다.
              </Content>
              <Content component="ul">
                <Content component="li">가상머신의 컴퓨트 정보</Content>
                <Content component="li">가상머신에 연결할 스토리지용 디스크 정보</Content>
                <Content component="li">네트워크 트래픽 처리를 위한 NIC 정보</Content>
                <Content component="li">호스트 NIC 설정 및 가상머신 네트워크 정보</Content>
              </Content>
              <Content component="p">
                필요한 정보를 먼저 준비하십시오. 정보가 준비되었다면 "다음" 버튼을 눌러 가상머신 배포를 시작합니다.
              </Content>
            </Content>
          </div>
        </WizardStep>

        <WizardStep
          name="가상머신 장치 구성"
          id="storage-vm-device"
          steps={[
            <WizardStep name="컴퓨트" id="storage-vm-compute" key="storage-vm-compute">
              <div className="ct-storage-vm-wizard__content">
                <Content>
                  <Content component="p">
                    스토리지 가상머신을 구성하기 위해 CPU, Memory 등을 어떻게 구성할지 결정해야 합니다.
                    다음의 컴퓨트 자원 항목에 구성하고자 하는 자원의 값을 입력하십시오.
                  </Content>
                </Content>
                <Form className="ct-storage-vm-wizard__section ct-storage-vm-wizard__form-horizontal" isHorizontal>
                  <FormGroup label="CPU" isRequired fieldId="storage-vm-cpu">
                    <FormSelect
                      id="storage-vm-cpu"
                      value={cpu}
                      onChange={(_event, value) => setCpu(String(value))}
                    >
                      {VM_CPU_OPTIONS.map(({ value, label }) => (
                        <FormSelectOption key={value} value={value} label={label} />
                      ))}
                    </FormSelect>
                  </FormGroup>
                  <FormGroup label="Memory" isRequired fieldId="storage-vm-memory">
                    <FormSelect
                      id="storage-vm-memory"
                      value={memory}
                      onChange={(_event, value) => setMemory(String(value))}
                    >
                      {VM_MEMORY_OPTIONS.map(({ value, label }) => (
                        <FormSelectOption key={value} value={value} label={label} />
                      ))}
                    </FormSelect>
                  </FormGroup>
                  <FormGroup label="ROOT Disk" fieldId="storage-vm-root-disk">
                    <TextInput id="storage-vm-root-disk" value={ROOT_DISK} readOnly />
                  </FormGroup>
                </Form>
                <Alert
                  isInline
                  title="컴퓨트 자원 구성 시 참고사항"
                  variant="info"
                  customIcon={<InfoCircleIcon />}
                  className="ct-storage-vm-wizard__info"
                >
                  <Content component="p">
                    스토리지의 성능 최적화를 위해 스토리지센터 가상머신의 컴퓨트 자원은 가상머신이 컨트롤 할
                    디스크의 수 및 가용량에 따라 적정하게 선택해야 합니다.
                  </Content>
                  <Content component="p">
                    가상머신이 컨트롤 할 호스트의 디스크가 10개 이내이면 8 vCore를, 그 이상이면 16 vCore 이상을 선택하십시오.
                    메모리는 컨트롤할 호스트의 디스크 용량이 10TB 이내이면 16GiB를, 10 ~ 30 TB이면 32GiB를,
                    30TB를 초과하면 64GiB를 선택해야 합니다.
                  </Content>
                  <Content component="p">
                    ROOT Disk의 크기는 150GiB이며 디스크는 Thin Provisioning 방식으로 제공됩니다.
                  </Content>
                </Alert>
              </div>
            </WizardStep>,
            <WizardStep name="디스크 초기화" id="storage-vm-disk-initialize" key="storage-vm-disk-initialize">
              <div className="ct-storage-vm-wizard__content">
                <StorageDiskPreparation ref={diskPreparation} isActive={isOpen && activeStepId === "storage-vm-disk-initialize"}
                  onStatus={onDiskPreparationStatus} onContinue={continueAfterDiskPreparation} />
              </div>
            </WizardStep>,
            <WizardStep name="디스크" id="storage-vm-disk" key="storage-vm-disk" isDisabled={!diskPreparationPassed}>
              <div className="ct-storage-vm-wizard__content">
                <Content>
                  <Content component="p">
                    스토리지 가상머신이 스토리지용 디스크로 관리할 호스트의 디스크를 선택해야 합니다.
                    가상머신에 호스트의 디스크를 구성하는 방식을 먼저 선택한 후, 적합한 디스크를 선택하여 구성합니다.
                  </Content>
                </Content>
                <Form className="ct-storage-vm-wizard__section ct-storage-vm-wizard__form-horizontal" isHorizontal>
                  <FormGroup label="디스크 구성 방식" isRequired fieldId="storage-vm-disk-mode">
                    <div className="ct-storage-vm-wizard__inline">
	                      <Radio
	                        id="storage-vm-disk-raid"
	                        name="storage-vm-disk-mode"
	                        label="PCI Passthrough"
	                        isChecked={diskMode === "rp"}
	                        onChange={() => handleDiskModeChange("rp")}
	                      />
	                      <Radio id="storage-vm-disk-passthrough" name="storage-vm-disk-mode" label="Disk Passthrough"
                            isChecked={diskMode === "dp"} onChange={() => handleDiskModeChange("dp")} />
	                      {allowLun && <Radio
	                        id="storage-vm-disk-lun"
	                        name="storage-vm-disk-mode"
	                        label="LUN Passthrough"
	                        isChecked={diskMode === "lp"}
	                        onChange={() => handleDiskModeChange("lp")}
	                      />}
	                    </div>
	                  </FormGroup>
	                  <FormGroup label="디바이스 장치" isRequired fieldId="storage-vm-disk-target">
	                    {diskLoadState === "loading" ? (
	                      <Alert
	                        isInline
	                        variant="info"
	                        title="디스크 목록을 불러오는 중입니다."
	                        className="ct-storage-vm-wizard__info"
	                      />
	                    ) : diskLoadState === "error" ? (
	                      <Alert
	                        isInline
	                        variant="danger"
	                        title="디스크 목록을 불러오지 못했습니다."
	                        className="ct-storage-vm-wizard__info"
	                      >
	                        {diskLoadError}
	                      </Alert>
	                    ) : currentDiskOptions.length === 0 ? (
	                      <Alert
	                        isInline
	                        variant="warning"
	                        title="선택 가능한 디스크가 없습니다."
	                        className="ct-storage-vm-wizard__info"
	                      >
	                        {diskMode === "rp"
	                          ? "PCI Passthrough로 할당할 컨트롤러를 찾지 못했습니다."
	                          : diskMode === "dp" ? "Disk Passthrough로 할당할 물리 디스크를 찾지 못했습니다."
	                          : "할당할 LUN 디스크를 찾지 못했습니다."}
	                      </Alert>
	                    ) : (
	                      <div className="ct-storage-vm-wizard__disk-list">
	                        {currentDiskOptions.map((disk) => {
	                          const id = `storage-vm-disk-${disk.value.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
	                          return <div key={disk.value} className="ct-storage-vm-wizard__disk-item">
	                            {disk.isDisabled ? <UnavailableStorageDisk id={id} label={disk.label} reason={disk.disabledReason} /> : (
	                              <Checkbox id={id} label={disk.label} isChecked={selectedDisks.includes(disk.value)}
	                                onChange={(_event, checked) => toggleSelectedDisk(disk.value, checked)} />
	                            )}
	                          </div>;
	                        })}
	                      </div>
	                    )}
	                  </FormGroup>
                </Form>
                <Alert
                  isInline
                  title="디스크 자원 구성 시 참고사항"
                  variant="info"
                  customIcon={<InfoCircleIcon />}
                  className="ct-storage-vm-wizard__info"
                >
                  <Content component="p">
                    가장 좋은 성능을 제공하는 방식은 RAID Passthrough 입니다. 단, 호스트에 2개 이상의 RAID 장치가 있어서
                    호스트 OS RAID가 독립적으로 구성되어 있을 때 사용 가능합니다.
                  </Content>
                  <Content component="p">
                    PCI Passthrough를 사용할 수 없는 경우에는 디스크 전체를 가상머신에 할당하는 Disk Passthrough 방식을 선택하십시오.
                  </Content>
                </Alert>
              </div>
            </WizardStep>,
            <WizardStep name="네트워크" id="storage-vm-network" key="storage-vm-network">
              <div className="ct-storage-vm-wizard__content">
                <Content>
                  <Content component="p">
                    스토리지 가상머신을 클러스터링하고 관리할 뿐 아니라 데이터를 가상머신 간에 전송하고 복제할 수 있는
                    NIC를 가상머신에 구성해야 합니다. 가상머신의 NIC를 구성하기 위한 방식을 선택한 후 표시된 장치를 가상머신에 할당합니다.
                  </Content>
                </Content>
                {nicLoadState === "loading" && (
                  <Alert
                    isInline
                    variant="info"
                    title="NIC 목록을 불러오는 중입니다."
                    className="ct-storage-vm-wizard__info"
                  />
                )}
                {nicLoadState === "error" && (
                  <Alert
                    isInline
                    variant="danger"
                    title="NIC 목록을 불러오지 못했습니다."
                    className="ct-storage-vm-wizard__info"
                  >
                    {nicLoadError}
                  </Alert>
                )}
                <Form className="ct-storage-vm-wizard__section ct-storage-vm-wizard__form-horizontal" isHorizontal>
	                  <FormGroup label="관리 NIC용 Bridge" isRequired fieldId="storage-vm-mgmt-bridge">
	                    <NicSelect
	                      id="storage-vm-mgmt-bridge"
	                      value={mgmtBridge}
	                      onChange={setMgmtBridge}
	                      options={bridgeOptions}
	                      placeholder={selectionPrompt("관리 NIC용 Bridge")}
	                    />
	                  </FormGroup>
	                  <FormGroup label="스토리지 NIC 구성 방식" isRequired fieldId="storage-vm-storage-mode">
	                    <div className="ct-storage-vm-wizard__network-modes" role="radiogroup" aria-label="스토리지 NIC 구성 방식">
	                      {(["np", "npb", "bn"] as const).map((mode) => {
	                        const { id, label, description } = STORAGE_TRAFFIC_MODES[mode];
	                        return (
	                          <Tooltip key={mode} content={description} aria="none" trigger="mouseenter" maxWidth="none"
	                            className="ct-storage-vm-wizard__network-tooltip">
	                            <div>
	                              <Radio
	                                id={id}
	                                name="storage-vm-storage-mode"
	                                label={label}
	                                aria-describedby={`${id}-description`}
	                                isChecked={storageTrafficMode === mode}
	                                onChange={() => handleStorageTrafficModeChange(mode)}
	                              />
	                              <span id={`${id}-description`} className="pf-v6-screen-reader">{description}</span>
	                            </div>
	                          </Tooltip>
	                        );
	                      })}
	                    </div>
	                  </FormGroup>
	                  {renderStorageNetwork("pn")}
	                  {renderStorageNetwork("cn")}
	                </Form>
	                <Alert
	                  isInline
	                  title="네트워크 자원 구성 시 참고사항"
	                  variant="info"
	                  customIcon={<InfoCircleIcon />}
	                  className="ct-storage-vm-wizard__info"
	                >
	                  <Content component="p">
	                    관리 NIC는 호스트 브리지에 연결합니다. 스토리지 네트워크는 선택한 구성 방식에 맞게 설정하세요.
	                  </Content>
	                  <Content component="ul">
	                    <li><strong>{STORAGE_TRAFFIC_MODES.np.label}</strong>에서는 PN과 CN에 서로 다른 물리 NIC를 한 개씩 선택합니다.</li>
	                    <li><strong>{STORAGE_TRAFFIC_MODES.npb.label}</strong>에서는 PN·CN에 서로 다른 NIC를 두 개씩 지정하고 본딩을 설정합니다.</li>
	                    <li><strong>{STORAGE_TRAFFIC_MODES.bn.label}</strong>에서는 PN용과 CN용으로 서로 다른 호스트 브리지를 선택합니다.</li>
	                  </Content>
	                </Alert>
	              </div>
	            </WizardStep>,
          ]}
        />

        <WizardStep name="클러스터 및 네트워크 정보" id="storage-vm-additional">
          <div className="ct-storage-vm-wizard__content">
            <Form className="ct-storage-vm-wizard__form-horizontal" isHorizontal>
              <div className="ct-storage-vm-wizard__table-wrap">
                <div className="ct-storage-vm-wizard__table-title">클러스터 구성 프로파일</div>
                {(clusterConfigLoadError || !clusterConfigLoaded) && (
                  <Alert
                    isInline
                    title={clusterConfigLoadError
                      ? "cluster.json 정보를 불러오지 못했습니다."
                      : "cluster.json 정보를 불러오는 중입니다."}
                    variant={clusterConfigLoadError ? "warning" : "info"}
                    className="ct-storage-vm-wizard__info"
                  />
                )}
                <table className="ct-storage-vm-wizard__table" aria-label="클러스터 구성 프로파일">
                  <thead>
                    <tr>
                      <th>순번</th>
                      <th>호스트명</th>
                      <th>호스트 IP</th>
                      <th>SCVM<br />MNGT IP</th>
                      <th>호스트 PN IP</th>
                      <th>SCVM PN IP</th>
                      <th>SCVM CN IP</th>
                    </tr>
                  </thead>
                  <tbody>
                    {hosts.slice(0, hostCount).map((row, idx) => (
                      <tr key={`storage-vm-host-row-${idx}`}>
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
                            value={row.scvmCnIp}
                            isDisabled={hostsFileMode === "existing"}
                            onChange={(_event, value) => updateHost(idx, "scvmCnIp", value)}
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <FormGroup label="호스트명(SCVM)" isRequired fieldId="storage-vm-hostname">
                <TextInput
                  id="storage-vm-hostname"
                  value={scvmHostname}
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setScvmHostname(value)}
                />
              </FormGroup>
              <FormGroup label="관리 NIC IP" isRequired fieldId="storage-vm-mgmt-ip">
                <TextInput
                  id="storage-vm-mgmt-ip"
                  value={mgmtIp}
                  placeholder="xxx.xxx.xxx.xxx/xx 형식으로 입력"
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setMgmtIp(value)}
                />
              </FormGroup>
              <FormGroup label="관리 NIC Gateway" fieldId="storage-vm-mgmt-gateway">
                <TextInput
                  id="storage-vm-mgmt-gateway"
                  value={mgmtGateway}
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setMgmtGateway(value)}
                />
              </FormGroup>
              <FormGroup label="관리 NIC DNS" fieldId="storage-vm-mgmt-dns">
                <TextInput
                  id="storage-vm-mgmt-dns"
                  value={mgmtDns}
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setMgmtDns(value)}
                />
              </FormGroup>
              <FormGroup label={pnIpLabel} isRequired fieldId="storage-vm-storage-ip">
                <TextInput
                  id="storage-vm-storage-ip"
                  value={storageIp}
                  placeholder="xxx.xxx.xxx.xxx/xx 형식으로 입력"
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setStorageIp(value)}
                />
              </FormGroup>
              <FormGroup label={cnIpLabel} isRequired fieldId="storage-vm-replica-ip">
                <TextInput
                  id="storage-vm-replica-ip"
                  value={replicaIp}
                  placeholder="xxx.xxx.xxx.xxx/xx 형식으로 입력"
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setReplicaIp(value)}
                />
              </FormGroup>
              {!usesExistingCenter && <FormGroup label="CCVM 관리 IP" isRequired fieldId="storage-vm-ccvm-ip">
                <TextInput
                  id="storage-vm-ccvm-ip"
                  value={ccvmMgmtIp}
                  placeholder="xxx.xxx.xxx.xxx 형식으로 입력"
                  isDisabled={hostsFileMode === "existing"}
                  onChange={(_event, value) => setCcvmMgmtIp(value)}
                />
              </FormGroup>}
            </Form>
          </div>
        </WizardStep>

        <WizardStep name="설정확인" id="storage-vm-review">
          <div className="ct-storage-vm-wizard__content">
            <Content>
              <Content component="p">
                스토리지센터 VM의 배포를 위해 입력한 설정 정보는 다음과 같습니다. 입력한 정보를 수정하고자 하는 경우,
                해당 탭으로 이동하여 정보를 수정하십시오. 모든 정보를 확인한 후 "배포"를 시작합니다.
              </Content>
            </Content>
            <div className="ct-storage-vm-wizard__review-accordion">
              <div className="ct-storage-vm-wizard__review-section">
                <button
                  type="button"
                  className="ct-storage-vm-wizard__review-header"
                  onClick={() => setReviewOpen((prev) => ({ ...prev, device: !prev.device }))}
                >
                  <span>가상머신 장치 구성</span>
                  <span className={reviewOpen.device ? "ct-storage-chevron ct-storage-chevron--open" : "ct-storage-chevron"}>▾</span>
                </button>
                {reviewOpen.device && (
                  <div className="ct-storage-vm-wizard__review-body">
                    <DescriptionList isCompact className="ct-storage-vm-wizard__review-detail">
                      <DescriptionListGroup>
                        <DescriptionListTerm>CPU</DescriptionListTerm>
                        <DescriptionListDescription>{cpu} vCore</DescriptionListDescription>
                      </DescriptionListGroup>
                      <DescriptionListGroup>
                        <DescriptionListTerm>Memory</DescriptionListTerm>
                        <DescriptionListDescription>{memory} GiB</DescriptionListDescription>
	                      </DescriptionListGroup>
	                      <DescriptionListGroup>
	                        <DescriptionListTerm>ROOT Disk</DescriptionListTerm>
	                        <DescriptionListDescription>{ROOT_DISK}</DescriptionListDescription>
	                      </DescriptionListGroup>
	                      <DescriptionListGroup>
	                        <DescriptionListTerm>Data Disk</DescriptionListTerm>
	                        <DescriptionListDescription>
	                          {selectedDiskLabels.length > 0
	                            ? selectedDiskLabels.map((disk) => `${diskModeLabel} : ${disk}`).join("\n")
	                            : "미입력"}
	                        </DescriptionListDescription>
	                      </DescriptionListGroup>
	                      <DescriptionListGroup>
	                        <DescriptionListTerm>네트워크</DescriptionListTerm>
	                        <DescriptionListDescription>
	                          {buildManagementTrafficReview()}
	                        </DescriptionListDescription>
	                        {buildStorageTrafficReview().map((line) => (
	                          <DescriptionListDescription key={line}>{line}</DescriptionListDescription>
	                        ))}
	                        <DescriptionListDescription>스토리지 NIC 구성 방식 : {storageTrafficModeLabel}</DescriptionListDescription>
	                      </DescriptionListGroup>
                    </DescriptionList>
                  </div>
                )}
              </div>

              <div className="ct-storage-vm-wizard__review-section">
                <button
                  type="button"
                  className="ct-storage-vm-wizard__review-header"
                  onClick={() => setReviewOpen((prev) => ({ ...prev, additional: !prev.additional }))}
                >
                  <span>클러스터 및 네트워크 정보</span>
                  <span className={reviewOpen.additional ? "ct-storage-chevron ct-storage-chevron--open" : "ct-storage-chevron"}>▾</span>
                </button>
                {reviewOpen.additional && (
                  <div className="ct-storage-vm-wizard__review-body">
	                    <DescriptionList isCompact className="ct-storage-vm-wizard__review-detail">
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
                            className="ct-storage-vm-wizard__review-textarea"
                          />
                        </DescriptionListDescription>
                      </DescriptionListGroup>
                      <DescriptionListGroup>
                        <DescriptionListTerm>호스트명(SCVM)</DescriptionListTerm>
                        <DescriptionListDescription>{scvmHostname}</DescriptionListDescription>
	                      </DescriptionListGroup>
	                      <DescriptionListGroup>
	                        <DescriptionListTerm>관리네트워크</DescriptionListTerm>
	                        <DescriptionListDescription>
	                          IP Addr : {mgmtIp || "미입력"}
	                          <br />
	                          Gateway : {mgmtGateway || "미입력"}
	                          <br />
	                          DNS : {mgmtDns || "미입력"}
	                        </DescriptionListDescription>
	                      </DescriptionListGroup>
	                      <DescriptionListGroup>
	                        <DescriptionListTerm>스토리지네트워크</DescriptionListTerm>
	                        <DescriptionListDescription>
	                          {pnIpLabel} : {storageIp || "미입력"}
	                          <br />
	                          {cnIpLabel} : {replicaIp || "미입력"}
	                        </DescriptionListDescription>
	                      </DescriptionListGroup>
                      {!usesExistingCenter && <DescriptionListGroup>
                        <DescriptionListTerm>CCVM 관리 IP</DescriptionListTerm>
                        <DescriptionListDescription>{ccvmMgmtIp}</DescriptionListDescription>
                      </DescriptionListGroup>}
                    </DescriptionList>
                  </div>
                )}
              </div>

            </div>
          </div>
        </WizardStep>

        <WizardStep name="구성" id="storage-vm-deploy">
          <div className="ct-storage-vm-wizard__content">
            <TaskProgress />
            <Content>
              <Content component="p">{deploySummary}</Content>
            </Content>
            <div className="ct-storage-vm-wizard__status-list">
              {deployPhases.map(({ id, label }, index) => {
                const status = deployPhaseStatus(index);
                return <div key={id} className={wizardStatusRowClass(status)}>
                  <WizardStepStatusLabel status={status} ariaLabel={`${label} 진행 중`} />
                  <span className="ct-wizard-status-row__text">{label}</span>
                </div>;
              })}
            </div>
			{deployError && <Alert isInline variant="danger" title="SCVM 배포 실패">{deployError}</Alert>}
          </div>
        </WizardStep>

        <WizardStep name="완료" id="storage-vm-finish">
          <div className="ct-storage-vm-wizard__content">
            <Content>
              {missingOnly ? (
                <Content component="p">현재 호스트에 새 스토리지센터 VM이 배포되었습니다.</Content>
              ) : (
                <>
                  <Content component="p">스토리지 가상머신을 배포 완료하였습니다.</Content>
                  <Content component="p">
                    다음의 내용을 참고하여 배포된 스토리지 가상머신을 이용해 스토리지 클러스터를 구성해야 합니다.
                  </Content>
                  <Content component="ul">
                    <Content component="li">모든 호스트에 스토리지센터 가상머신 배포 확인</Content>
                    <Content component="li">스토리지센터 구성하기</Content>
                    <Content component="li">스토리지센터 대시보드 접속</Content>
                    <Content component="li">스토리지 디바이스 및 스토리지 풀 생성</Content>
                  </Content>
                </>
              )}
              {joinExistingCluster && !isAdditionalHost && (
                <Content component="p">스토리지센터 대시보드에서 새 SCVM을 기존 Glue 클러스터에 연결해 주세요.</Content>
              )}
              {(!missingOnly || isAdditionalHost) && (
                <>
                  <Content component="p">
                    호스트 추가 구성의 스토리지센터 가상머신을 배포한 경우 Glue 대시보드에 접속하여 호스트를 추가합니다.
                  </Content>
                  <Content component="p">위 작업은 ABLESTACK 구성 마법사 및 스토리지센터 대시보드에서 진행합니다.</Content>
                </>
              )}
            </Content>
          </div>
        </WizardStep>
      </Wizard>
    </Modal>
    {isOpen && editingBond && (
      <StorageBondSettingsModal
        key={editingBond}
        role={editingBond}
        members={selectedBondNics[editingBond].map((value) => ({ value, label: getOptionLabel(nicOptions, value) }))}
        settings={storageBonds[editingBond]}
        otherBond={storageBonds[editingBond === "pn" ? "cn" : "pn"]}
        onSave={(settings) => {
          setStorageBonds((bonds) => ({ ...bonds, [editingBond]: settings }));
          setEditingBond(null);
        }}
        onClose={() => setEditingBond(null)}
      />
    )}
    <Modal
      isOpen={showDeployConfirm}
      variant="small"
      aria-label="스토리지센터 가상머신 배포 진행 확인"
      onClose={() => setShowDeployConfirm(false)}
    >
      <ModalHeader title="스토리지센터 가상머신 배포 진행" />
      <ModalBody>
        <Content component="p">스토리지센터 가상머신 배포를 진행하시겠습니까?</Content>
      </ModalBody>
      <ModalFooter>
		<Button variant="primary" onClick={executeDeploy}>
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
      aria-label="스토리지센터 가상머신 배포 취소 확인"
      onClose={() => setShowCancelConfirm(false)}
    >
      <ModalHeader title="스토리지센터 가상머신 배포 취소" />
      <ModalBody>
        <Content component="p">
          스토리지센터 가상머신 배포를 취소하시겠습니까? 입력된 데이터는 초기화 됩니다.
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
