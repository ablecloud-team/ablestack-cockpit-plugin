import React from "react";
import {
  Alert, Button, Form, FormGroup, FormHelperText, FormSelect, FormSelectOption,
  HelperText, HelperTextItem, Modal, ModalBody, ModalFooter, ModalHeader, TextInput,
} from "@patternfly/react-core";
import { isIntegerInRange, isIpv4 } from "./validation";

export const BOND_MODE_LABELS = {
  "active-backup": "활성 백업",
  "balance-rr": "라운드 로빈",
  "balance-xor": "XOR 분산",
  broadcast: "브로드캐스트",
  "802.3ad": "802.3ad (LACP)",
  "balance-tlb": "송신 부하 분산 (TLB)",
  "balance-alb": "적응형 부하 분산 (ALB)",
};

type BondMode = keyof typeof BOND_MODE_LABELS;
export type StorageBondRole = "pn" | "cn";

export interface StorageBondSettings {
  name: string;
  mode: BondMode;
  mac: string;
  primary: string;
  monitoring: "mii" | "arp";
  interval: string;
  updelay: string;
  downdelay: string;
  arpTargets: string;
  lacpRate: "slow" | "fast";
  mtu: string;
}

const PRIMARY_MODES: BondMode[] = ["active-backup", "balance-tlb", "balance-alb"];
const ARP_MODES: BondMode[] = ["active-backup", "balance-rr", "balance-xor", "broadcast"];
const MAX_MILLISECONDS = 2147483647;
const DEFAULT_MTU = 9000;
const MIN_MTU = 68;
const MAX_MTU = 65535;

export const STORAGE_NETWORK_LABELS = { pn: "PN 네트워크", cn: "CN 네트워크" };

export function defaultStorageBond(role: StorageBondRole): StorageBondSettings {
  return {
    name: `bond-${role}`, mode: "active-backup", mac: "", primary: "", monitoring: "mii",
    interval: "100", updelay: "0", downdelay: "0", arpTargets: "", lacpRate: "slow", mtu: String(DEFAULT_MTU),
  };
}

function splitTargets(text: string): string[] {
  return text.split(/[\s,]+/).filter(Boolean);
}

export function storageBondRequest(bond: StorageBondSettings) {
  return {
    name: bond.name, mode: bond.mode, mac: bond.mac, primary: bond.primary,
    monitoring: bond.monitoring, interval_ms: Number(bond.interval), mtu: Number(bond.mtu),
    ...(bond.monitoring === "mii"
      ? { updelay_ms: Number(bond.updelay), downdelay_ms: Number(bond.downdelay) }
      : { arp_targets: splitTargets(bond.arpTargets) }),
    ...(bond.mode === "802.3ad" ? { lacp_rate: bond.lacpRate } : {}),
  };
}

interface StorageBondSettingsModalProps {
  role: StorageBondRole;
  members: { value: string; label: string }[];
  settings: StorageBondSettings;
  otherBond: StorageBondSettings;
  onSave: (settings: StorageBondSettings) => void;
  onClose: () => void;
}

export default function StorageBondSettingsModal({
  role, members, settings, otherBond, onSave, onClose,
}: StorageBondSettingsModalProps) {
  const [draft, setDraft] = React.useState(settings);
  const [error, setError] = React.useState("");
  const title = `${STORAGE_NETWORK_LABELS[role]} 본딩 설정`;
  const id = `storage-vm-bond-${role}`;
  const allowPrimary = PRIMARY_MODES.includes(draft.mode);
  const allowArp = ARP_MODES.includes(draft.mode);
  const update = <Key extends keyof StorageBondSettings>(key: Key, value: StorageBondSettings[Key]) => {
    setDraft((previous) => ({ ...previous, [key]: value }));
    setError("");
  };
  const changeMode = (mode: BondMode) => {
    setDraft((previous) => ({
      ...previous, mode,
      primary: PRIMARY_MODES.includes(mode) ? previous.primary : "",
      monitoring: ARP_MODES.includes(mode) ? previous.monitoring : "mii",
    }));
    setError("");
  };
  const save = () => {
    const name = draft.name.trim();
    const mac = draft.mac.trim().toLowerCase();
    if (!/^[a-z][a-z0-9_.-]{0,14}$/i.test(name) || /^(lo|enp0s2[0-4])$/.test(name)) {
      setError("본드 이름은 영문자로 시작하는 15자 이내의 인터페이스 이름으로 입력해 주세요.");
    } else if (name === otherBond.name) {
      setError("PN과 CN의 본드 이름은 서로 달라야 합니다.");
    } else if (mac && (!/^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$/.test(mac) ||
                       parseInt(mac.slice(0, 2), 16) % 2 !== 0 || mac === "00:00:00:00:00:00")) {
      setError("본드 MAC에 유니캐스트 MAC 주소를 입력해 주세요.");
    } else if (mac && mac === otherBond.mac) {
      setError("PN과 CN의 본드 MAC 주소는 서로 달라야 합니다.");
    } else if (!isIntegerInRange(draft.mtu, MIN_MTU, MAX_MTU)) {
      setError(`MTU는 ${MIN_MTU}~${MAX_MTU} 사이의 정수로 입력해 주세요.`);
    } else if (!isIntegerInRange(draft.interval, 1, MAX_MILLISECONDS)) {
      setError("링크 검사 주기를 1 이상의 정수로 입력해 주세요.");
    } else if (draft.monitoring === "mii" && [draft.updelay, draft.downdelay].some((delay) =>
      !isIntegerInRange(delay, 0, MAX_MILLISECONDS) || Number(delay) % Number(draft.interval) !== 0)) {
      setError("링크 동작 및 해제 지연 시간은 검사 주기의 배수로 입력해 주세요.");
    } else {
      if (draft.monitoring === "arp") {
        const targets = splitTargets(draft.arpTargets);
        if (!targets.length || targets.length > 16 || new Set(targets).size !== targets.length || targets.some((target) =>
          !isIpv4(target) || /(?:^|\.)0\d/.test(target) || target === "0.0.0.0" || target === "255.255.255.255" ||
          (Number(target.split(".")[0]) >= 224 && Number(target.split(".")[0]) <= 239))) {
          setError("중복되지 않는 ARP 대상 유니캐스트 IPv4 주소를 1~16개 입력해 주세요.");
          return;
        }
      }
      onSave({ ...draft, name, mac, mtu: String(Number(draft.mtu)) });
    }
  };

  return (
    <Modal isOpen variant="medium" aria-label={title} onClose={onClose}>
      <ModalHeader title={title} />
      <ModalBody>
        <Form id={id} onSubmit={(event) => { event.preventDefault(); save(); }}>
          <FormGroup label="본드 이름" fieldId={`${id}-name`} isRequired>
            <TextInput id={`${id}-name`} value={draft.name} maxLength={15} onChange={(_, value) => update("name", value)} />
          </FormGroup>
          <FormGroup label="멤버 NIC" fieldId={`${id}-members`}>
            <ul id={`${id}-members`} className="pf-v6-c-list">
              {members.map(({ value, label }) => <li key={value}>{label}</li>)}
            </ul>
          </FormGroup>
          <FormGroup label="본드 MAC 주소" fieldId={`${id}-mac`}>
            <TextInput id={`${id}-mac`} value={draft.mac} placeholder="자동" onChange={(_, value) => update("mac", value)} />
          </FormGroup>
          <FormGroup label="본딩 모드" fieldId={`${id}-mode`}>
            <FormSelect id={`${id}-mode`} value={draft.mode} onChange={(_, value) => changeMode(value as BondMode)}>
              {Object.entries(BOND_MODE_LABELS).map(([value, label]) => <FormSelectOption key={value} value={value} label={label} />)}
            </FormSelect>
          </FormGroup>
          {allowPrimary && <FormGroup label="주 NIC" fieldId={`${id}-primary`}>
            <FormSelect id={`${id}-primary`} value={draft.primary} onChange={(_, value) => update("primary", value)}>
              <FormSelectOption value="" label="자동" />
              {members.map(({ value, label }) => <FormSelectOption key={value} value={value} label={label} />)}
            </FormSelect>
          </FormGroup>}
          {draft.mode === "802.3ad" && <FormGroup label="LACP 전송 주기" fieldId={`${id}-lacp-rate`}>
            <FormSelect id={`${id}-lacp-rate`} value={draft.lacpRate} onChange={(_, value) => update("lacpRate", value as StorageBondSettings["lacpRate"])}>
              <FormSelectOption value="slow" label="느림 (30초)" />
              <FormSelectOption value="fast" label="빠름 (1초)" />
            </FormSelect>
          </FormGroup>}
          <FormGroup label="링크 모니터링" fieldId={`${id}-monitoring`}>
            <FormSelect id={`${id}-monitoring`} value={draft.monitoring} onChange={(_, value) => update("monitoring", value as StorageBondSettings["monitoring"])}>
              <FormSelectOption value="mii" label="MII (권장)" />
              {allowArp && <FormSelectOption value="arp" label="ARP" />}
            </FormSelect>
          </FormGroup>
          <FormGroup label="검사 주기 (ms)" fieldId={`${id}-interval`}>
            <TextInput id={`${id}-interval`} type="number" min={1} value={draft.interval} onChange={(_, value) => update("interval", value)} />
          </FormGroup>
          {draft.monitoring === "mii" ? <>
            <FormGroup label="링크 동작 지연 (ms)" fieldId={`${id}-updelay`}>
              <TextInput id={`${id}-updelay`} type="number" min={0} value={draft.updelay} onChange={(_, value) => update("updelay", value)} />
            </FormGroup>
            <FormGroup label="링크 해제 지연 (ms)" fieldId={`${id}-downdelay`}>
              <TextInput id={`${id}-downdelay`} type="number" min={0} value={draft.downdelay} onChange={(_, value) => update("downdelay", value)} />
            </FormGroup>
          </> : <FormGroup label="ARP 대상 IPv4" fieldId={`${id}-arp-targets`} isRequired>
            <TextInput id={`${id}-arp-targets`} value={draft.arpTargets} placeholder="쉼표로 구분" onChange={(_, value) => update("arpTargets", value)} />
          </FormGroup>}
          <FormGroup label="MTU" fieldId={`${id}-mtu`} isRequired>
            <TextInput id={`${id}-mtu`} type="number" min={MIN_MTU} max={MAX_MTU} value={draft.mtu}
              aria-describedby={`${id}-mtu-help`} onChange={(_, value) => update("mtu", value)} />
            <FormHelperText>
              <HelperText id={`${id}-mtu-help`}><HelperTextItem>본드와 멤버 NIC 두 개에 같은 MTU를 적용합니다.</HelperTextItem></HelperText>
            </FormHelperText>
          </FormGroup>
          {error && <Alert isInline variant="danger" title={error} />}
        </Form>
      </ModalBody>
      <ModalFooter>
        <Button type="submit" form={id} variant="primary">저장</Button>
        <Button variant="link" onClick={onClose}>취소</Button>
      </ModalFooter>
    </Modal>
  );
}
