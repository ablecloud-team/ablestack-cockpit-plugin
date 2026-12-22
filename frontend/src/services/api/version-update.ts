import { requestCubeApi } from "./client.ts";

export type VersionUpdateType = "all" | "mold" | "packages" | "tools";
export interface MoldUpdateCredentials {
  username: string;
  password: string;
  api_url?: string;
}

export interface VersionUpdateInfo {
  mountPath: string;
  copyPath: string;
  currentOsVersion: string;
  currentMoldVersion: string;
  targetOsVersion: string;
  targetMoldVersion: string;
  currentKernel: string;
  targetKernel: string;
  updateType: VersionUpdateType;
  updateLabel: string;
  updateScript: string;
  workUpdateScript: string;
  packageCount: number;
  rpmOnly: boolean;
  maintenanceSupported: boolean;
  clusterType: string;
  standalone: boolean;
  rolePackages: Record<"host" | "scvm" | "ccvm", string[]> | null;
}

export interface VersionUpdateRunResult extends VersionUpdateInfo {
  message: string;
  stdout: string;
  stderr: string;
  background: boolean;
  logFile: string;
}

export interface VersionUpdateJob {
    id: string;
    state: string;
    stage: string;
    detail: string;
}

export interface VersionUpdateLog {
    job?: VersionUpdateJob;
  logFile: string;
  text: string;
}

interface VersionUpdateResponse {
  code?: number | string;
  val?: unknown;
  retname?: string;
  message?: string;
  action?: string;
}

interface VersionUpdateInfoResponse {
  mount_path?: string;
  copy_path?: string;
  current_os_version?: string;
  current_mold_version?: string;
  target_os_version?: string;
  target_mold_version?: string;
  current_ablestack_version?: string;
  target_ablestack_version?: string;
  update_type?: string;
  update_label?: string;
  update_script?: string;
  work_update_script?: string;
  message?: string;
  stdout?: string;
  stderr?: string;
  current_kernel?: string;
  target_kernel?: string;
  background?: boolean;
  log_file?: string;
  package_count?: number;
  rpm_only?: boolean;
  maintenance_supported?: boolean;
  cluster_type?: string;
  standalone?: boolean;
  role_packages?: Record<"host" | "scvm" | "ccvm", string[]>;
}

function normalizeString(value: unknown): string {
    return typeof value === "string" || typeof value === "number"
        ? String(value).trim()
        : "";
}

function isSuccessCode(code: number | string | undefined): boolean {
    return code === undefined || String(code) === "200";
}

function responseMessage(response: VersionUpdateResponse, fallback: string): string {
    const message = normalizeString(response.message);

    if (message) {
        return message;
    }

    const val = response.val;

    if (typeof val === "string" && val.trim()) {
        return val.trim();
    }

    if (typeof val === "object" && val !== null && "message" in val) {
        const valMessage = normalizeString((val as { message?: unknown }).message);

        if (valMessage) {
            return valMessage;
        }
    }

    return fallback;
}

function infoValue(response: VersionUpdateResponse): VersionUpdateInfoResponse {
    const value = response.val;

    if (typeof value === "object" && value !== null && !Array.isArray(value)) {
        return value as VersionUpdateInfoResponse;
    }

    return {};
}

function normalizeUpdateType(value: unknown): VersionUpdateType {
    const updateType = normalizeString(value).toLowerCase();
    return updateType === "mold" || updateType === "tools" || updateType === "packages" ? updateType : "all";
}

function normalizeVersionInfo(response: VersionUpdateResponse): VersionUpdateInfo {
    const val = infoValue(response);
    const updateType = normalizeUpdateType(val.update_type);

    return {
        packageCount: Number(val.package_count) || 0,
        rpmOnly: val.rpm_only === true,
        maintenanceSupported: val.maintenance_supported !== false,
        clusterType: normalizeString(val.cluster_type).toLowerCase(),
        standalone: val.standalone === true,
        rolePackages: val.role_packages || null,
        mountPath: normalizeString(val.mount_path),
        copyPath: normalizeString(val.copy_path),
        currentOsVersion: normalizeString(val.current_os_version) ||
            normalizeString(val.current_ablestack_version),
        currentMoldVersion: normalizeString(val.current_mold_version),
        targetOsVersion: normalizeString(val.target_os_version) ||
            normalizeString(val.target_ablestack_version),
        targetMoldVersion: normalizeString(val.target_mold_version),
        currentKernel: normalizeString(val.current_kernel),
        targetKernel: normalizeString(val.target_kernel),
        updateType,
        updateLabel: normalizeString(val.update_label) ||
            (updateType === "tools" ? "ABLESTACK Tools 업데이트" : updateType === "mold" ? "Mold 업데이트" :
                updateType === "packages" ? "기타 업데이트" : "전체 업데이트"),
        updateScript: normalizeString(val.update_script),
        workUpdateScript: normalizeString(val.work_update_script),
    };
}

function normalizeRunResult(response: VersionUpdateResponse): VersionUpdateRunResult {
    const val = infoValue(response);
    const info = normalizeVersionInfo(response);

    return {
        ...info,
        message: responseMessage(response, "ABLESTACK 업데이트 실행이 완료되었습니다."),
        stdout: normalizeString(val.stdout),
        stderr: normalizeString(val.stderr),
        background: val.background === true,
        logFile: normalizeString(val.log_file),
    };
}

function assertSuccess(response: VersionUpdateResponse, fallback: string) {
    if (!isSuccessCode(response.code)) {
        throw new Error(responseMessage(response, fallback));
    }
}

export async function fetchVersionUpdateInfo(
    mountPath: string,
    updateType: VersionUpdateType
): Promise<VersionUpdateInfo> {
    const parsed = await requestCubeApi<VersionUpdateResponse>(
        "/api/v1/cube/version/update",
        {
            method: "POST",
            connectTimeoutSeconds: 10,
            maxTimeSeconds: 30,
            body: {
                action: "info",
                mount_path: mountPath,
                update_type: updateType,
            },
        }
    );

    assertSuccess(parsed, "업데이트 버전 정보를 확인할 수 없습니다.");

    return normalizeVersionInfo(parsed);
}

export async function runVersionUpdate(
    mountPath: string,
    updateType: VersionUpdateType,
    credentials?: MoldUpdateCredentials,
    noMaintenance = false,
    noHA = false
): Promise<VersionUpdateRunResult> {
    const parsed = await requestCubeApi<VersionUpdateResponse>(
        "/api/v1/cube/version/update",
        {
            method: "POST",
            connectTimeoutSeconds: 10,
            maxTimeSeconds: 21630,
            body: {
                action: "run",
                mount_path: mountPath,
                update_type: updateType,
                ...(updateType !== "tools" && noMaintenance ? { no_maintenance: true } : {}),
                ...(updateType !== "tools" && noHA ? { no_ha: true } : {}),
                ...(updateType !== "tools" && credentials ? { mold_credentials: credentials } : {}),
            },
        }
    );

    assertSuccess(parsed, "ABLESTACK 업데이트 실행에 실패했습니다.");

    return normalizeRunResult(parsed);
}

export async function fetchVersionUpdateLog(updateType: VersionUpdateType, jobId?: string): Promise<VersionUpdateLog> {
    const parsed = await requestCubeApi<VersionUpdateResponse>("/api/v1/cube/version/update", {
        method: "POST",
        connectTimeoutSeconds: 10,
        maxTimeSeconds: 30,
        body: { action: "log", update_type: updateType, ...(jobId ? { job_id: jobId } : {}) },
    });
    assertSuccess(parsed, "업데이트 로그를 불러올 수 없습니다.");
    const val = infoValue(parsed) as VersionUpdateInfoResponse & { text?: string; job?: VersionUpdateJob };
    return { logFile: normalizeString(val.log_file), text: normalizeString(val.text), job: val.job };
}
