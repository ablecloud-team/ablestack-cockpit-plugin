import React from "react";
import { CardFooter } from "@patternfly/react-core";
import {
  RhStandardClusterIcon,
  RhStandardStorageIcon,
  RhStandardStorageStackIcon,
  RhStandardVirtualServerIcon,
  RhStandardVirtualStorageIcon,
  RhStandardVirtualStorageStackIcon,
} from "@patternfly/react-icons";
import { STATUS_LOADING_LABEL, STATUS_UNKNOWN_LABEL, StatusLoadingMessage } from "./status-loading";

type StatusMeta = { label: string; color: "green" | "orange" | "red" };
const VM_MISSING_LABEL = "미배포";

const CLUSTER_STATUS: Record<string, StatusMeta> = {
  HEALTH_OK: { label: "정상", color: "green" },
  HEALTH_WARN: { label: "경고", color: "orange" },
  HEALTH_ERR: { label: "오류", color: "red" },
};

export function clusterStatusMeta(status: string, isCollecting = false): StatusMeta {
  if (isCollecting) return { label: STATUS_LOADING_LABEL, color: "orange" };
  return CLUSTER_STATUS[status.toUpperCase()] ?? { label: STATUS_UNKNOWN_LABEL, color: "orange" };
}

export function storageClusterStatusMeta(status: string, maintenanceActive: boolean, isCollecting = false): StatusMeta {
  return maintenanceActive && !isCollecting
    ? { ...CLUSTER_STATUS.HEALTH_WARN, label: "유지보수 모드" }
    : clusterStatusMeta(status, isCollecting);
}

export function vmStatusMeta(status: string, isCollecting = false): StatusMeta {
  if (isCollecting) return { label: STATUS_LOADING_LABEL, color: "orange" };

  switch (status.trim().toLowerCase()) {
    case "running": return { label: "실행 중", color: "green" };
    case "not deployed": return { label: VM_MISSING_LABEL, color: "orange" };
    case "shutoff":
    case "shut off":
    case "stopped": return { label: "정지", color: "red" };
    case "shutdown":
    case "in shutdown": return { label: "종료 중", color: "orange" };
    case "paused": return { label: "일시 정지", color: "orange" };
    case "pmsuspended": return { label: "절전 상태", color: "orange" };
    case "blocked":
    case "idle": return { label: "유휴 상태", color: "orange" };
    case "crashed": return { label: "비정상 종료", color: "orange" };
    case "health_err": return CLUSTER_STATUS.HEALTH_ERR;
    default: return { label: STATUS_UNKNOWN_LABEL, color: "orange" };
  }
}

interface StatusCardFooterProps {
  name: string;
  kind: "cluster" | "vm";
  status: StatusMeta;
  isCollecting: boolean;
}

export function StatusCardFooter({ name, kind, status, isCollecting }: StatusCardFooterProps) {
  let message: string;
  const tone = status.color === "red" ? "danger" : status.color === "green" ? "success" : "warning";

  if (isCollecting) {
    message = `${name} 상태를 확인하고 있습니다.`;
  } else if (kind === "vm" && status.label === VM_MISSING_LABEL) {
    message = `${name}이 배포되지 않았습니다.`;
  } else if (status.label === STATUS_UNKNOWN_LABEL) {
    message = `${name} 상태 정보를 확인할 수 없습니다.`;
  } else if (kind === "cluster") {
    message = `${name} 상태가 ${status.label}입니다.`;
  } else {
    const state = / (중|상태)$/.test(status.label) ? status.label : `${status.label} 상태`;
    message = `${name}이 ${state}입니다.`;
  }

  return (
    <CardFooter className="ct-status-card__footer" style={{ color: `var(--pf-t--global--text--color--status--${tone}--default)` }}>
      {isCollecting ? <StatusLoadingMessage>{message}</StatusLoadingMessage> : message}
    </CardFooter>
  );
}

const STATUS_CARD_ICONS = {
  cloud: RhStandardClusterIcon,
  "cloud-vm": RhStandardVirtualServerIcon,
  storage: RhStandardStorageStackIcon,
  "storage-vm": RhStandardVirtualStorageIcon,
  gfs: RhStandardStorageStackIcon,
  disk: RhStandardStorageIcon,
  powerflex: RhStandardVirtualStorageStackIcon,
};

interface StatusCardHeadingProps {
  title: string;
  subtitle?: string;
  tone: keyof typeof STATUS_CARD_ICONS;
}

interface InfoItemProps {
  label: string;
  children: React.ReactNode;
  full?: boolean;
  mono?: boolean;
}

interface UsageProgressProps {
  label: string;
  value: string;
}

interface StorageCapacitySummaryProps {
  replicaSize: number | null;
  total: string;
  usable: string;
  available: string;
  used: string;
  usagePercentage: string;
}

interface NicGroupProps {
  title: string;
  items: Array<{
    label: string;
    value: string;
  }>;
}

interface DotStatusProps {
  tone: string;
  children: React.ReactNode;
}

function isKnownValue(value: string | undefined | null): value is string {
  const normalized = String(value ?? "").trim().toUpperCase();

  return normalized !== "" && normalized !== "N/A";
}

export function formatStorageUsage(used?: string, available?: string, usagePercentage?: string): string {
  return [
    isKnownValue(used) ? `${used} 사용 중` : "",
    isKnownValue(available) ? `${available} 남음` : "",
    isKnownValue(usagePercentage) ? `사용률 ${usagePercentage.trim().replace(/\s*%$/, " %")}` : "",
  ].filter(Boolean).join(" / ") || "N/A";
}

export function stripStatusLabel(value: string, label: string): string {
  if (!isKnownValue(value)) {
    return "";
  }

  return value.replace(new RegExp(`^${label}\\s*:\\s*`, "i"), "").trim();
}

export function nicName(value: string): string {
  if (!isKnownValue(value)) {
    return "";
  }

  const parentMatch = value.match(/\(Parent\s*:\s*([^)]+)\)/i);

  if (parentMatch?.[1]) {
    return parentMatch[1].trim().toLowerCase();
  }

  const parentOnlyMatch = value.match(/^Parent\s*:\s*(.+)$/i);

  if (parentOnlyMatch?.[1]) {
    return parentOnlyMatch[1].trim().toLowerCase();
  }

  const typeOnlyMatch = value.match(/^NIC Type\s*:\s*(.+)$/i);

  if (typeOnlyMatch?.[1]) {
    return typeOnlyMatch[1].replace(/\s*\(.*\)\s*$/, "").trim().toLowerCase();
  }

  return value.trim().toLowerCase();
}

export function statusIpWithPrefix(ipValue: string, prefixValue: string): string {
  const ip = stripStatusLabel(ipValue, "IP");
  const prefix = stripStatusLabel(prefixValue, "PREFIX");

  if (!ip) {
    return "";
  }

  return prefix ? `${ip}/${prefix}` : ip;
}

export function parseUsagePercent(value: string): number | null {
  const match = value.match(/(\d+(?:\.\d+)?)\s*%/);

  if (!match) {
    return null;
  }

  return Math.max(0, Math.min(100, Number(match[1])));
}

export function compactStorageCapacity(value: string): string {
  const match = value.match(/^전체\s+(.+?)\s+중\s+(.+?)\s+사용\s+중\s+\(사용률\s+(.+?)\)$/);

  if (!match) {
    return value;
  }

  return `${match[2]} / ${match[1]} (${match[3]})`;
}

function deriveUsedCapacity(capacity: string | undefined, available: string | undefined): string | null {
  if (!capacity || !available) {
    return null;
  }

  const capacityMatch = capacity.match(/^(\d+(?:\.\d+)?)\s*([kmgtpe]i?b?|[kmgtpe])$/i);
  const availableMatch = available.match(/^(\d+(?:\.\d+)?)\s*([kmgtpe]i?b?|[kmgtpe])$/i);

  if (!capacityMatch || !availableMatch) {
    return null;
  }

  const capacityUnit = capacityMatch[2].toUpperCase();
  const availableUnit = availableMatch[2].toUpperCase();

  if (capacityUnit !== availableUnit) {
    return null;
  }

  const used = Number(capacityMatch[1]) - Number(availableMatch[1]);

  if (!Number.isFinite(used) || used < 0) {
    return null;
  }

  const roundedUsed = Number.isInteger(used) ? String(used) : used.toFixed(2).replace(/\.?0+$/, "");

  return `${roundedUsed}${capacityMatch[2]}`;
}

export function compactDiskUsage(value: string): string {
  const capacity = value.match(/^([^(]+?)\s*\(/)?.[1]?.trim();
  const rawUsed = value.match(/사용\s+([^/()]+?)(?:\s*\/|\s*\))/)?.[1]?.trim();
  const available = value.match(/사용가능\s+([^/()]+?)(?:\s*\/|\s*\))/)?.[1]?.trim();
  const usageRate = value.match(/사용률\s+([^/()]+?)\)/)?.[1]?.trim();
  const used = rawUsed || deriveUsedCapacity(capacity, available) || undefined;

  if (!capacity || !usageRate) {
    return value;
  }

  const details = [
    used ? `${used} 사용` : "",
    available ? `${available} 가능` : "",
    `전체 ${capacity}`,
  ].filter(Boolean);

  return `${details.join(" / ")} (${usageRate})`;
}

export function StatusCardHeading({
  title,
  subtitle,
  tone,
}: StatusCardHeadingProps) {
  const Icon = STATUS_CARD_ICONS[tone];
  return (
    <div className="ct-status-card__title-group">
      <div className={`ct-status-card__icon ct-status-card__icon--${tone}`} aria-hidden="true">
        <Icon />
      </div>
      <div className="ct-status-card__title-text">
        <span className="ct-status-card__title-main">{title}</span>
        {subtitle && <span className="ct-status-card__subtitle">{subtitle}</span>}
      </div>
    </div>
  );
}

export function InfoGrid({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={["ct-status-card__info-grid", className].filter(Boolean).join(" ")}>
      {children}
    </div>
  );
}

export function InfoItem({ label, children, full = false, mono = false }: InfoItemProps) {
  return (
    <div className={`ct-status-card__info-item${full ? " ct-status-card__info-item--full" : ""}`}>
      <span className="ct-status-card__info-label">{label}</span>
      <span className={`ct-status-card__info-value${mono ? " ct-status-card__info-value--mono" : ""}`}>
        {children}
      </span>
    </div>
  );
}

export function UsageProgress({ label, value }: UsageProgressProps) {
  const percent = parseUsagePercent(value);

  return (
    <div className="ct-status-card__progress">
      <div className="ct-status-card__progress-header">
        <span className="ct-status-card__info-label">{label}</span>
        <span className="ct-status-card__progress-value">{value}</span>
      </div>
      <div className="ct-status-card__progress-track">
        <div
          className="ct-status-card__progress-fill"
          style={{ inlineSize: `${percent ?? 0}%` }}
        />
      </div>
    </div>
  );
}

export function StorageCapacitySummary({
  replicaSize,
  total,
  usable,
  available,
  used,
  usagePercentage,
}: StorageCapacitySummaryProps) {
  const percent = parseUsagePercent(usagePercentage);
  const isReplicated = replicaSize !== null;
  const progressValue = formatStorageUsage(used, available, usagePercentage);

  return (
    <div className="ct-status-card__capacity">
      <div className="ct-status-card__capacity-header">
        <span className="ct-status-card__info-label">스토리지 용량</span>
        {isReplicated && isKnownValue(total) && (
          <span className="ct-status-card__info-label">물리 전체 용량 {total}</span>
        )}
      </div>
      <div className="ct-status-card__capacity-grid">
        <div className="ct-status-card__capacity-item">
          <span>{isReplicated ? `전체 용량 (Replica ${replicaSize})` : "물리 전체 용량"}</span>
          <strong>{isReplicated ? usable : total}</strong>
        </div>
        <div className="ct-status-card__capacity-item">
          <span>{isReplicated ? "사용 중인 용량" : "물리 사용 중인 용량"}</span>
          <strong>{used}</strong>
        </div>
        <div className="ct-status-card__capacity-item">
          <span>{isReplicated ? "사용 가능 용량" : "물리 여유 용량"}</span>
          <strong>{isKnownValue(available) ? available : "N/A"}</strong>
        </div>
      </div>
      <div className="ct-status-card__capacity-usage">
        <span className="ct-status-card__info-label">{isReplicated ? "사용량" : "물리 사용량"}</span>
        <span className="ct-status-card__progress-value">{progressValue}</span>
      </div>
      <div className="ct-status-card__capacity-bar">
        <div
          className="ct-status-card__capacity-fill"
          style={{ inlineSize: `${percent ?? 0}%` }}
        />
      </div>
    </div>
  );
}

export function CardDivider() {
  return <div className="ct-status-card__divider" />;
}

export function DotStatus({ tone, children }: DotStatusProps) {
  const normalizedTone = String(tone || "grey").toLowerCase();

  return (
    <span className={`ct-card-dot-status ct-card-dot-status--${normalizedTone}`}>
      {children}
    </span>
  );
}

export function NicGroup({ title, items }: NicGroupProps) {
  const knownItems = items.filter((item) => isKnownValue(item.value));

  return (
    <div className="ct-status-card__nic-group">
      <div className="ct-status-card__nic-title">{title}</div>
      <div className="ct-status-card__nic-grid">
        {knownItems.length > 0
          ? knownItems.map((item) => (
              <div className="ct-status-card__nic-item" key={`${item.label}-${item.value}`}>
                <span className="ct-status-card__nic-label">{item.label}</span>
                <span className="ct-status-card__nic-value">{item.value}</span>
              </div>
            ))
          : (
              <div className="ct-status-card__nic-item">
                <span className="ct-status-card__nic-label">상태</span>
                <span className="ct-status-card__nic-value">N/A</span>
              </div>
            )}
      </div>
    </div>
  );
}
