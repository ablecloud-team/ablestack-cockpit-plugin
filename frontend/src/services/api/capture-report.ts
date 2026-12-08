import cockpit from "cockpit";
import { isIpv4 } from "../../wizard/validation";

export type ReportDeployment = "hci" | "vm" | "standalone";
export type ReportService = "glue" | "mold" | "wall";
type EndpointKind = "cockpit" | ReportService;

export const REPORT_SERVICES = {
  glue: { name: "Glue", port: "18443" },
  mold: { name: "Mold", port: "18080" },
  wall: { name: "Wall", port: "18081" },
} as const;

export const REPORT_HOST_LIMIT = 128;
export const REPORT_EVIDENCE_CATEGORIES = ["설치", "네트워크 이중화", "물리 전원 케이블 이중화", "HA(고가용성)"] as const;
export const REPORT_SELECTORS = ["user", "password", "submit", "domain", "ready", "busy", "frame", "authenticated", "login_error"] as const;
export const WALL_DASHBOARDS = ["overview", "hosts", "vms"] as const;

export interface ReportAccount {
  username: string;
  password: string;
}

export interface ReportEndpoint {
  name: string;
  source: "ip" | "url" | "ccvm";
  address: string;
  port: string;
  loginUrl: string;
  domain: string;
  allowUntrustedTls: boolean;
  settleSeconds: string;
  timeoutSeconds: string;
  expectedRoute: string;
  readyText: string;
  selectors: Partial<Record<typeof REPORT_SELECTORS[number], string>>;
}

export interface ReportHost {
  endpoint: ReportEndpoint;
  account: ReportAccount;
}

export interface ReportEvidence {
  category: typeof REPORT_EVIDENCE_CATEGORIES[number];
  name: string;
  png: string;
  note: string;
}

export interface ReportDraft {
  project: string;
  operator: string;
  deployment: ReportDeployment;
  details: boolean;
  directory: string;
  timeoutSeconds: string;
  ccvmIp: string;
  masterHost: number;
  sharedHostAccount: boolean;
  cockpit: ReportAccount;
  hosts: ReportHost[];
  services: Record<ReportService, ReportHost>;
  dashboards: Partial<Record<typeof WALL_DASHBOARDS[number], string>>;
  vmGroup: string;
  evidence: ReportEvidence[];
}

const account = (username: string): ReportAccount => ({ username, password: "" });

function endpoint(name: string, source: ReportEndpoint["source"] = "ip"): ReportEndpoint {
  return {
    name, source, address: "", port: "", loginUrl: "", domain: "", allowUntrustedTls: false,
    settleSeconds: "", timeoutSeconds: "", expectedRoute: "", readyText: "", selectors: {},
  };
}

export function reportHost(index: number): ReportHost {
  return { endpoint: endpoint("Cube " + String(index + 1).padStart(2, "0")), account: account("root") };
}

export function reportDeployment(clusterType: string): ReportDeployment {
  if (clusterType === "ablestack-hci" || clusterType === "ablestack-hci-filesystem") return "hci";
  return clusterType === "ablestack-standalone" ? "standalone" : "vm";
}

export const defaultReportHostCount = (mode: ReportDeployment) => ({ hci: 3, vm: 2, standalone: 1 })[mode];

export function createReportDraft(clusterType: string): ReportDraft {
  const deployment = reportDeployment(clusterType);
  return {
    project: "", operator: "", deployment, details: true, directory: "/var/lib/ablestack/reports",
    timeoutSeconds: "45", ccvmIp: "", masterHost: 0, sharedHostAccount: true, cockpit: account("root"),
    hosts: Array.from({ length: defaultReportHostCount(deployment) }, (_, index) => reportHost(index)),
    services: {
      glue: { endpoint: endpoint("Glue"), account: account("ablestack") },
      mold: { endpoint: endpoint("Mold"), account: account("admin") },
      wall: { endpoint: endpoint("Wall", "ccvm"), account: account("admin") },
    },
    dashboards: {}, vmGroup: "", evidence: [],
  };
}

export function reportServices(deployment: ReportDeployment): ReportService[] {
  return deployment === "hci" ? ["glue", "mold", "wall"] : ["mold", "wall"];
}

function textValue(value: string, label: string, maximum = Infinity) {
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > maximum || /[\x00-\x1f]/.test(value)) {
    throw new Error(label + " 값을 확인해 주세요.");
  }
  return trimmed;
}

function boundedNumber(value: string, label: string, minimum: number, maximum: number, allowDecimal = false) {
  const pattern = allowDecimal ? /^\d+(?:\.\d+)?$/ : /^\d+$/;
  const number = Number(value);
  if (!pattern.test(value) || number < minimum || number > maximum) {
    throw new Error(label + "에 " + minimum + "~" + maximum + " 범위의 값을 입력해 주세요.");
  }
  return number;
}

function hasIp(value: string) {
  if (isIpv4(value)) return true;
  if (!/^[0-9a-f:.]+$/i.test(value) || !value.includes(":")) return false;
  try {
    return new URL("http://[" + value + "]/").hostname.startsWith("[");
  } catch {
    return false;
  }
}

function ipValue(value: string, label: string) {
  const ip = value.trim();
  if (!hasIp(ip)) throw new Error(label + "에 IPv4 또는 IPv6 주소를 입력해 주세요.");
  return ip;
}

function httpUrl(value: string, label: string) {
  const address = value.trim();
  try {
    const url = new URL(address);
    if (!/^https?:\/\//i.test(address) || /[\s\\]/.test(address) || url.username || url.password || url.port === "0") {
      throw new Error();
    }
    return url;
  } catch {
    throw new Error(label + "에 HTTP 또는 HTTPS 주소를 입력해 주세요.");
  }
}

function directoryPath(value: string) {
  const path = textValue(value, "보고서 저장 경로");
  if (!path.startsWith("/")) throw new Error("보고서 저장 경로를 절대 경로로 입력해 주세요.");
  return path;
}

function checkedAccount(credential: ReportAccount, label: string): ReportAccount {
  const username = textValue(credential.username, label + " 사용자 이름");
  if (!credential.password || credential.password === "CHANGE_ME") throw new Error(label + " 비밀번호를 입력해 주세요.");
  return { username, password: credential.password };
}

function checkedEndpoint(kind: EndpointKind, source: ReportEndpoint, accountName: string, inheritedIp = "") {
  const name = textValue(source.name, "대상 이름", 42);
  const defaultPort = kind === "cockpit" ? "19090" : REPORT_SERVICES[kind].port;
  const port = source.source !== "url" && source.port ? boundedNumber(source.port, name + " 포트", 1, 65535) : undefined;
  const ip = source.source === "url" ? "" : ipValue(source.source === "ccvm" ? inheritedIp : source.address, name + " IP");
  const ipHost = ip.includes(":") ? "[" + ip + "]" : ip;
  const scheme = kind === "mold" ? "http" : "https";
  const base = source.source === "url" ? httpUrl(source.address, name + " URL") :
    new URL(scheme + "://" + ipHost + ":" + (port ?? defaultPort) + (kind === "mold" ? "/client/" : "/"));
  const login = source.loginUrl.trim() && httpUrl(source.loginUrl, name + " 로그인 URL");
  if (login && login.origin !== base.origin) throw new Error(name + "의 로그인 URL은 접속 주소와 동일한 사이트여야 합니다.");
  const selectorEntries = Object.entries(source.selectors).filter(([, value]) => value.trim());

  return {
    name, account: accountName, allow_untrusted_tls: source.allowUntrustedTls,
    ...(source.source === "url" ? { url: source.address.trim() } : {
      ...(source.source === "ip" ? { ip } : {}), ...(port !== undefined ? { port } : {}),
    }),
    ...(login ? { login_url: source.loginUrl.trim() } : {}),
    ...(source.domain.trim() ? { domain: textValue(source.domain, name + " 도메인") } : {}),
    ...(source.readyText.trim() ? { ready_text: textValue(source.readyText, name + " 표시 확인 문구") } : {}),
    ...(source.expectedRoute.trim() ? { expected_route: textValue(source.expectedRoute, name + " 확인 경로") } : {}),
    ...(selectorEntries.length ? { selectors: Object.fromEntries(selectorEntries.map(([key, value]) => [key, textValue(value, name + " 화면 선택자")])) } : {}),
    ...(source.settleSeconds ? { settle_seconds: boundedNumber(source.settleSeconds, name + " 화면 안정 대기 시간", 0, 60, true) } : {}),
    ...(source.timeoutSeconds ? { timeout_seconds: boundedNumber(source.timeoutSeconds, name + " 응답 제한 시간", 3, 300) } : {}),
  };
}

function checkedEvidence(entry: ReportEvidence, index: number) {
  const title = "추가 증빙 " + (index + 1);
  const png = textValue(entry.png, title + " PNG 경로");
  if (!png.startsWith("/") || !png.toLowerCase().endsWith(".png")) {
    throw new Error(title + "에 호스트의 PNG 절대 경로를 입력해 주세요.");
  }
  return {
    category: entry.category, name: textValue(entry.name, title + " 검증 내용", 84), png,
    ...(entry.note.trim() ? { note: textValue(entry.note, title + " 비고", 100) } : {}),
  };
}

export function buildCaptureReport(draft: ReportDraft) {
  const output_directory = directoryPath(draft.directory);
  const project = textValue(draft.project, "현장명", 50);
  const operator = draft.operator.trim() ? textValue(draft.operator, "작업자", 50) : "";
  const timeout_seconds = boundedNumber(draft.timeoutSeconds, "기본 응답 제한 시간", 3, 300);
  const minimum = draft.deployment === "hci" ? 0 : 1;
  if (draft.hosts.length < minimum || draft.hosts.length > REPORT_HOST_LIMIT) {
    throw new Error("Cube 호스트 수를 확인해 주세요.");
  }
  const accounts: Record<string, ReportAccount> = {};
  if (draft.hosts.length > 0 && draft.sharedHostAccount) accounts.cockpit = checkedAccount(draft.cockpit, "Cube 공통");
  const hosts = draft.hosts.map((host, index) => {
    const name = draft.sharedHostAccount ? "cockpit" : "cockpit_" + (index + 1);
    if (!draft.sharedHostAccount) accounts[name] = checkedAccount(host.account, "Cube " + (index + 1));
    return checkedEndpoint("cockpit", host.endpoint, name);
  });
  if (hosts.length !== new Set(hosts.map(({ name }) => name)).size) throw new Error("Cube 호스트 이름은 서로 달라야 합니다.");
  const master = draft.details ? hosts[draft.masterHost] : undefined;
  if (draft.details && hosts.length && !master) throw new Error("CCVM에 접속할 Cube 호스트를 선택해 주세요.");
  const wallUsesCcvm = draft.services.wall.endpoint.source === "ccvm";
  const ccvm = (draft.details || wallUsesCcvm) && draft.ccvmIp.trim() ? ipValue(draft.ccvmIp, "CCVM IP") : "";
  const mold = draft.services.mold.endpoint;
  const inheritedIp = !wallUsesCcvm ? "" : ccvm || (mold.source === "url"
    ? httpUrl(mold.address, "Mold URL").hostname.replace(/^\[|\]$/g, "") : mold.address.trim());
  if (wallUsesCcvm && !hasIp(inheritedIp)) throw new Error("Wall 기본 주소를 사용하려면 CCVM IP를 입력해 주세요.");

  const services = Object.fromEntries(reportServices(draft.deployment).map((kind) => {
    const name = REPORT_SERVICES[kind].name;
    accounts[kind] = checkedAccount(draft.services[kind].account, name);
    const target = checkedEndpoint(kind, draft.services[kind].endpoint, kind, inheritedIp);
    if (kind !== "wall" || !draft.details) return [kind, target];
    const dashboards = Object.fromEntries(Object.entries(draft.dashboards).flatMap(([key, value]) => {
      if (!value.trim()) return [];
      if (!/^\/d\/[a-z0-9_-]+(?:\/[a-z0-9_-]+)?\/?$/i.test(value.trim())) {
        throw new Error("Wall 대시보드 경로를 /d/UID/이름 형식으로 입력해 주세요.");
      }
      return [[key, value.trim()]];
    }));
    return [kind, { ...target, ...(Object.keys(dashboards).length ? { dashboards } : {}),
      ...(draft.vmGroup.trim() ? { vm_group: textValue(draft.vmGroup, "Wall VM 그룹") } : {}) }];
  }));
  const evidence = draft.evidence.map(checkedEvidence);
  return {
    output_directory,
    config: {
      project, deployment_type: draft.deployment, capture_details: draft.details, timeout_seconds,
      accounts, hosts, services,
      ...(operator ? { operator } : {}), ...(master ? { master_host: master.name } : {}),
      ...(ccvm ? { ccvm_ip: ccvm } : {}),
      ...(evidence.length ? { verification_evidence: evidence } : {}),
    },
  };
}

export interface CaptureReportResult {
  path: string;
  filename: string;
  size: number;
  partial: boolean;
}

export async function generateCaptureReport(request: ReturnType<typeof buildCaptureReport>): Promise<CaptureReportResult> {
  const process = cockpit.spawn(
    ["/usr/bin/python3", "/usr/share/cockpit/ablestack/python/report/capture_report_job.py"],
    { err: "ignore" },
  );
  process.input(JSON.stringify(request));
  const output = await process;
  const response = JSON.parse(output) as { report?: CaptureReportResult; error?: string };
  if (!response.report) throw new Error(response.error || "보고서 생성 결과를 확인할 수 없습니다.");
  return response.report;
}

export async function captureReportDownload(report: CaptureReportResult): Promise<string> {
  const file = cockpit.file(report.path, { binary: true, max_read_size: report.size });
  try {
    const bytes = await file.read();
    if (!bytes?.byteLength) throw new Error("생성된 PPTX 파일을 읽을 수 없습니다.");
    return URL.createObjectURL(new Blob([new Uint8Array(bytes).buffer], {
      type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }));
  } finally {
    file.close();
  }
}
