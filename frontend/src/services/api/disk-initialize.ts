import { requestCubeApi } from "./client";

export const DISK_ERASE_CONFIRMATION = "확인했습니다";
export type DiskInitializationScope = "local" | "gfs";
export interface DiskInitializationTarget {
  path: string;
  identity: string;
  label: string;
  can_initialize: boolean;
  reason: string;
  state: string;
  required_paths?: string[];
}
export interface DiskInitializationResult {
  path: string;
  status: "completed" | "failed";
  message: string;
}

export async function fetchDiskInitializationInventory(scope: DiskInitializationScope = "local"): Promise<{hostname:string; disks:DiskInitializationTarget[]}> {
  const path = "/api/v1/cube/disk/initialize" + (scope === "gfs" ? "?scope=gfs" : "");
  const response = await requestCubeApi<{code:number; hostname:string; disks:DiskInitializationTarget[]; val?:string; message?:string}>(path);
  if (Number(response.code) !== 200 || !Array.isArray(response.disks)) {
    throw new Error(response.message || response.val || "디스크 초기화 목록을 조회하지 못했습니다.");
  }
  return response;
}

export async function initializeDisks(devices:DiskInitializationTarget[], confirmation:string, scope: DiskInitializationScope = "local") {
  if (confirmation !== DISK_ERASE_CONFIRMATION) throw new Error("확인 문구를 정확히 입력하세요.");
  const response = await requestCubeApi<{code:number; success:boolean; results:DiskInitializationResult[]; val?:string; message?:string}>(
    "/api/v1/cube/disk/initialize", {method:"POST", body:{confirmation,
      ...(scope === "gfs" ? {scope} : {}), devices:devices.map(({path,identity})=>({path,identity}))},
      ...(scope === "gfs" ? {maxTimeSeconds: 3600} : {})});
  if (Number(response.code) !== 200 || !Array.isArray(response.results)) {
    throw new Error(response.message || response.val || "디스크 초기화 결과를 확인하지 못했습니다.");
  }
  return response;
}
