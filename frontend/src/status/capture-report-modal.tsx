import React from "react";
import {
  Alert, Button, Checkbox, Content, Form, FormGroup, FormSelect, FormSelectOption, Grid, GridItem,
  Modal, ModalBody, ModalFooter, ModalHeader, TextInput,
} from "@patternfly/react-core";
import {
  REPORT_EVIDENCE_CATEGORIES, REPORT_HOST_COUNTS, REPORT_SELECTORS, REPORT_SERVICES, WALL_DASHBOARDS,
  buildCaptureReport, buildExistingCaptureReport, captureReportDownload, createReportDraft, generateCaptureReport, glueReportAddress,
  reportServices, type CaptureReportFormat, type CaptureReportResult, type ReportAccount, type ReportDeployment,
  type ReportDraft, type ReportEndpoint, type ReportHost, type ReportService,
} from "../services/api/capture-report";
import { fetchClusterConfigProfile, type ClusterConfigProfile } from "../services/api/cluster-config";
import { fetchStorageCenterUrl } from "../services/api/storage-cluster-status";
import "./capture-report-modal.scss";

const REPORT_FORMATS = ["pptx", "docx"] as const;

type InputOptions = {
  id: string;
  label: string;
  value: string;
  onChange?: (value: string) => void;
  required?: boolean;
  type?: "text" | "password" | "number";
  placeholder?: string;
  maxLength?: number;
  min?: number;
  max?: number;
  readOnly?: boolean;
};

function Field({ id, label, value, onChange, required, type, ...options }: InputOptions) {
  return <FormGroup label={label} fieldId={id} isRequired={required}>
    <TextInput id={id} type={type} value={value} onChange={onChange && ((_, next) => onChange(next))}
      autoComplete={type === "password" ? "new-password" : "off"} {...options} />
  </FormGroup>;
}

type AccountProps = {
  id: string; account: ReportAccount; onChange: (account: ReportAccount) => void;
};

function PasswordField({ id, label, account, onChange }: AccountProps & { label: string }) {
  return account.usePasswordEnv
    ? <Field id={id + "-password-env"} label={label + " 환경 변수 이름"} value={account.passwordEnv}
        placeholder="CUBE_REPORT_PASSWORD" onChange={(passwordEnv) => onChange({ ...account, passwordEnv })} required />
    : <Field id={id + "-password"} label={label} type="password" value={account.password}
        onChange={(password) => onChange({ ...account, password })} required />;
}

function AccountOptions({ id, account, onChange, showUsername = true }: AccountProps & { showUsername?: boolean }) {
  return <Grid hasGutter>
    {showUsername && <GridItem sm={6}><Field id={id + "-username"} label="사용자 이름" value={account.username}
      onChange={(username) => onChange({ ...account, username })} required /></GridItem>}
    <GridItem><Checkbox id={id + "-use-password-env"} label="비밀번호 환경 변수 사용"
      description={account.usePasswordEnv ? "보고서 실행 프로세스에 전달되는 환경 변수의 이름을 입력하세요." : undefined}
      isChecked={account.usePasswordEnv} onChange={(_, usePasswordEnv) => onChange({ ...account, usePasswordEnv })} /></GridItem>
  </Grid>;
}

function AddressField({ id, label, target, defaultPort, onChange }: {
  id: string;
  label?: string;
  target: ReportEndpoint;
  defaultPort: string;
  onChange?: (endpoint: ReportEndpoint) => void;
}) {
  const byUrl = target.source === "url";
  return <Field id={id + "-address"} label={(label || target.name) + (byUrl ? " 접속 URL" : " IP")}
    value={target.address} readOnly={!onChange} required={!!onChange}
    placeholder={onChange ? (byUrl ? "https://192.0.2.10:" + defaultPort + "/" : "192.0.2.10") : undefined}
    onChange={onChange && ((address) => onChange({ ...target, address }))} />;
}

function EndpointOptions({ id, target, onChange, defaultPort, defaultIp = "", allowCcvm = false, cockpitTarget = false }: {
  id: string;
  target: ReportEndpoint;
  onChange: (endpoint: ReportEndpoint) => void;
  defaultPort: string;
  defaultIp?: string;
  allowCcvm?: boolean;
  cockpitTarget?: boolean;
}) {
  const update = <K extends keyof ReportEndpoint>(key: K, value: ReportEndpoint[K]) => onChange({ ...target, [key]: value });
  const optionalFields = [
    ["loginUrl", "로그인 URL"], ["domain", "로그인 도메인"], ["readyText", "화면 표시 확인 문구"],
    ["expectedRoute", "예상 화면 경로"], ["settleSeconds", "화면 안정 대기 시간(초)"], ["timeoutSeconds", "응답 제한 시간(초)"],
  ] as const;

  return <>
    <Grid hasGutter>
      <GridItem sm={6}><Field id={id + "-name"} label="대상 이름" value={target.name} maxLength={42}
        onChange={(value) => update("name", value)} required /></GridItem>
      <GridItem sm={6}>
        <FormGroup label="접속 주소 방식" fieldId={id + "-source"}>
          <FormSelect id={id + "-source"} value={target.source}
            onChange={(_, source) => onChange({ ...target, source: source as ReportEndpoint["source"],
              address: source === "ip" ? defaultIp : "" })}>
            {allowCcvm && <FormSelectOption value="ccvm" label="CCVM 기본 주소 사용" />}
            <FormSelectOption value="ip" label="IP와 포트 지정" />
            <FormSelectOption value="url" label="전체 URL 지정" />
          </FormSelect>
        </FormGroup>
      </GridItem>
      {target.source !== "url" && <GridItem sm={6}>
        <Field id={id + "-port"} label="포트" type="number" min={1} max={65535} value={target.port}
          placeholder={defaultPort} onChange={(value) => update("port", value)} />
      </GridItem>}
      <GridItem>
        <Checkbox id={id + "-tls"} label="이 대상의 신뢰되지 않은 TLS 인증서 허용" isChecked={target.allowUntrustedTls}
          onChange={(_, checked) => update("allowUntrustedTls", checked)} />
      </GridItem>
      {optionalFields.map(([key, label]) => <GridItem key={key} sm={6}>
        <Field id={id + "-" + key} label={label} value={target[key]} onChange={(value) => update(key, value)} />
      </GridItem>)}
    </Grid>
    <details className="ct-capture-report__details">
      <summary>화면 선택자</summary>
      <Grid hasGutter>
        {REPORT_SELECTORS.filter((selector) => selector !== "frame" || cockpitTarget).map((selector) => <GridItem key={selector} sm={6}>
          <Field id={id + "-selector-" + selector} label={selector} value={target.selectors[selector] ?? ""}
            onChange={(value) => update("selectors", { ...target.selectors, [selector]: value })} />
        </GridItem>)}
      </Grid>
    </details>
  </>;
}

export default function CaptureReportModal({ clusterType, onClose }: { clusterType: string; onClose: () => void }) {
  const [draft, setDraft] = React.useState(() => createReportDraft(clusterType));
  const [profile, setProfile] = React.useState<ClusterConfigProfile | null>();
  const [source, setSource] = React.useState("form");
  const [sitePath, setSitePath] = React.useState("");
  const [report, setReport] = React.useState<CaptureReportResult | null>(null);
  const [downloadLinks, setDownloadLinks] = React.useState<Partial<Record<CaptureReportFormat, string>>>({});
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const editedAddresses = React.useRef(new Set<ReportService>());
  const services = reportServices(draft.deployment);
  const hostCount = draft.hosts.length;
  const cubeFieldWidth = hostCount > 1 && draft.sharedHostAccount ? 4 : 6;
  const supportsHostCount = (kind: ReportDeployment) => {
    const { minimum, maximum } = REPORT_HOST_COUNTS[kind];
    return hostCount >= minimum && hostCount <= maximum;
  };
  const hostError = profile === undefined ? "" : !hostCount ? "저장된 클러스터 구성에서 Cube 호스트 정보를 읽을 수 없습니다."
    : draft.hosts.some(({ endpoint }) => endpoint.source === "ip" && !endpoint.address) ? "클러스터 구성 파일의 Cube 관리 IP를 확인해 주세요."
      : !supportsHostCount(draft.deployment) ? "저장된 Cube 호스트 수와 구축 유형을 확인해 주세요." : "";

  const { pptx: pptxLink, docx: wordLink } = downloadLinks;
  React.useEffect(() => () => { if (pptxLink) URL.revokeObjectURL(pptxLink); }, [pptxLink]);
  React.useEffect(() => () => { if (wordLink) URL.revokeObjectURL(wordLink); }, [wordLink]);
  React.useEffect(() => {
    let active = true;
    void fetchClusterConfigProfile().then((saved) => {
      if (!active) return;
      const defaults = createReportDraft(clusterType, saved);
      setDraft((previous) => {
        const { mold, wall } = previous.services;
        return {
          ...previous, deployment: defaults.deployment, ccvmIp: previous.ccvmIp || defaults.ccvmIp,
          hosts: defaults.hosts.map((host) => ({ ...host, endpoint: { ...host.endpoint, allowUntrustedTls: previous.allowUntrustedTls } })),
          services: {
            ...previous.services,
            mold: editedAddresses.current.has("mold") ? mold : { ...mold, endpoint: { ...mold.endpoint, address: defaults.ccvmIp } },
            wall: editedAddresses.current.has("wall") ? wall : { ...wall, endpoint: { ...wall.endpoint, address: defaults.ccvmIp } },
          },
        };
      });
      setProfile(saved);
    }).catch(() => { if (active) setProfile(null); });
    return () => { active = false; };
  }, [clusterType]);
  React.useEffect(() => {
    if (draft.deployment !== "hci") return;
    let active = true;
    void fetchStorageCenterUrl().then((url) => {
      const defaults = glueReportAddress(url);
      if (!active) return;
      setDraft((previous) => {
        if (editedAddresses.current.has("glue")) return previous;
        const { glue } = previous.services;
        return { ...previous, services: { ...previous.services, glue: {
          ...glue, endpoint: { ...glue.endpoint, ...defaults, port: glue.endpoint.port || defaults.port,
            loginUrl: glue.endpoint.loginUrl || defaults.loginUrl },
        } } };
      });
    }).catch(() => { /* The active Glue IP can also be entered directly. */ });
    return () => { active = false; };
  }, [draft.deployment]);

  const update = <K extends keyof ReportDraft>(key: K, value: ReportDraft[K]) => {
    setDraft((previous) => ({ ...previous, [key]: value }));
  };
  const updateHost = (index: number, host: ReportHost) => update("hosts", draft.hosts.map((item, i) => i === index ? host : item));
  const updateService = (kind: ReportService, service: ReportHost) => {
    const previous = draft.services[kind].endpoint;
    if (service.endpoint.source !== previous.source || service.endpoint.address !== previous.address) {
      editedAddresses.current.add(kind);
    }
    setDraft((current) => ({ ...current, services: { ...current.services, [kind]: service } }));
  };

  const activeTargets = [...draft.hosts, ...services.map((kind) => draft.services[kind])];
  const allowedTargets = activeTargets.filter(({ endpoint }) => endpoint.allowUntrustedTls).length;
  const allTargetsAllowTls = allowedTargets === 0 ? false : allowedTargets === activeTargets.length ? true : null;
  const updateTls = (allowUntrustedTls: boolean) => {
    setDraft((previous) => {
      const change = (target: ReportHost) => ({ ...target, endpoint: { ...target.endpoint, allowUntrustedTls } });
      const { glue, mold, wall } = previous.services;
      return { ...previous, allowUntrustedTls, hosts: previous.hosts.map(change),
        services: { glue: change(glue), mold: change(mold), wall: change(wall) } };
    });
  };

  const clearSecrets = () => setDraft((previous) => ({
    ...previous, cockpit: { ...previous.cockpit, password: "" },
    hosts: previous.hosts.map((host) => ({ ...host, account: { ...host.account, password: "" } })),
    services: {
      glue: { ...previous.services.glue, account: { ...previous.services.glue.account, password: "" } },
      mold: { ...previous.services.mold, account: { ...previous.services.mold.account, password: "" } },
      wall: { ...previous.services.wall, account: { ...previous.services.wall.account, password: "" } },
    },
  }));

  const prepareDownloads = async (generated: CaptureReportResult) => {
    const files = { pptx: generated, docx: generated.word };
    const failures = await Promise.all(REPORT_FORMATS.map(async (format) => {
      const file = files[format];
      if (!file || downloadLinks[format]) return null;
      try {
        const href = await captureReportDownload(file, format);
        setDownloadLinks((previous) => ({ ...previous, [format]: href }));
        return null;
      } catch {
        return format.toUpperCase();
      }
    }));
    const unreadable = failures.filter(Boolean);
    if (unreadable.length) setError(unreadable.join("·") + " 파일을 읽을 수 없습니다. 호스트의 저장 경로를 확인해 주세요.");
  };

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy || report || (source === "form" && (profile === undefined || hostError))) return;
    setError("");
    setBusy(true);
    try {
      const request = source === "existing" ? buildExistingCaptureReport(draft.directory, sitePath, draft.operator) : buildCaptureReport(draft);
      const generated = await generateCaptureReport(request);
      clearSecrets();
      setReport(generated);
      await prepareDownloads(generated);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "보고서 작업에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  };

  const retryDownload = async () => {
    if (!report || busy) return;
    setError("");
    setBusy(true);
    try {
      await prepareDownloads(report);
    } finally {
      setBusy(false);
    }
  };

  return <Modal isOpen variant="large" aria-label="구축 결과 보고서 생성" className="ct-capture-report-modal"
    onClose={() => { if (!busy) onClose(); }}>
    <ModalHeader title="구축 결과 보고서 생성" />
    <ModalBody>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <Alert isInline variant="info" title={report ? "보고서 다운로드를 준비하고 있습니다." : "대상 화면을 수집해 보고서를 생성하고 있습니다."} />}
      {report ? <div className="ct-capture-report__section">
        <Alert isInline variant={report.partial ? "warning" : "success"}
          title={report.partial ? "일부 화면 캡처에 실패했습니다. 생성된 보고서에서 결과를 확인할 수 있습니다." : "구축 결과 보고서를 생성했습니다."} />
        <Content component="p">호스트 저장 경로 <code>{report.path}</code></Content>
        {report.word && <Content component="p">Word 저장 경로 <code>{report.word.path}</code></Content>}
        {report.word_error && <Alert isInline variant="warning" title={report.word_error} />}
        <div className="ct-capture-report__downloads">
          {pptxLink && <a className="pf-v6-c-button pf-m-primary" href={pptxLink} download={report.filename}>PPTX 다운로드</a>}
          {wordLink && report.word &&
            <a className="pf-v6-c-button pf-m-secondary" href={wordLink} download={report.word.filename}>Word 다운로드</a>}
          {!busy && (!pptxLink || (report.word && !wordLink)) &&
            <Button variant="secondary" onClick={retryDownload}>파일 다시 읽기</Button>}
        </div>
      </div> : <Form id="capture-report-form" onSubmit={create} noValidate>
        <fieldset disabled={busy} className="ct-capture-report__fields">
          <section className="ct-capture-report__section">
            <Content component="h3">보고서 정보</Content>
            {source === "existing" ? (
              <Field id="capture-report-site-path" label="호스트 site.json 경로" value={sitePath}
                placeholder="/var/lib/ablestack/reports/site.json" onChange={setSitePath} required />
            ) : (
              <Grid hasGutter>
                <GridItem sm={8}><Field id="capture-report-project" label="작업명" maxLength={50} value={draft.project}
                  onChange={(value) => update("project", value)} required /></GridItem>
                <GridItem sm={4}>
                  <FormGroup label="구축 유형" fieldId="capture-report-type" isRequired>
                    <FormSelect id="capture-report-type" value={draft.deployment} isDisabled={profile === undefined}
                      onChange={(_, value) => update("deployment", value as ReportDeployment)}>
                      <FormSelectOption value="hci" label="HCI" isDisabled={!supportsHostCount("hci")} />
                      <FormSelectOption value="vm" label="VM" isDisabled={!supportsHostCount("vm")} />
                      <FormSelectOption value="standalone" label="Standalone" isDisabled={!supportsHostCount("standalone")} />
                    </FormSelect>
                  </FormGroup>
                </GridItem>
              </Grid>
            )}
          </section>
          {source === "form" && <>
            <section className="ct-capture-report__section">
              <Content component="h3">Cube 호스트</Content>
              {profile === undefined && <Content component="p">Cube 호스트 정보를 불러오는 중입니다.</Content>}
              {hostError && <Alert isInline variant="warning" title={hostError} />}
              <Grid hasGutter>
                {profile && <GridItem sm={cubeFieldWidth}><Field id="capture-report-host-count" label="Cube 호스트 수"
                  value={String(hostCount)} readOnly /></GridItem>}
                {hostCount > 1 && <GridItem sm={cubeFieldWidth}>
                  <FormGroup label="Cube 비밀번호 입력 방식" fieldId="capture-report-cube-password-mode">
                    <FormSelect id="capture-report-cube-password-mode" value={draft.sharedHostAccount ? "shared" : "individual"}
                      onChange={(_, value) => update("sharedHostAccount", value === "shared")}>
                      <FormSelectOption value="shared" label="공통 비밀번호 사용" />
                      <FormSelectOption value="individual" label="호스트별 비밀번호 입력" />
                    </FormSelect>
                  </FormGroup>
                </GridItem>}
                {hostCount > 0 && draft.sharedHostAccount && <GridItem sm={cubeFieldWidth}>
                  <PasswordField id="capture-report-common" label={hostCount === 1 ? "Cube 비밀번호" : "Cube 공통 비밀번호"}
                    account={draft.cockpit} onChange={(account) => update("cockpit", account)} />
                </GridItem>}
                {draft.hosts.map((host, index) => {
                  const id = "capture-report-cube-" + (index + 1);
                  return <React.Fragment key={id}>
                    <GridItem sm={6}><AddressField id={id} target={host.endpoint} defaultPort="19090"
                      onChange={host.endpoint.source === "url" ? (endpoint) => updateHost(index, { ...host, endpoint }) : undefined} /></GridItem>
                    {!draft.sharedHostAccount && <GridItem sm={6}>
                      <PasswordField id={id} label={host.endpoint.name + " 비밀번호"} account={host.account}
                        onChange={(account) => updateHost(index, { ...host, account })} />
                    </GridItem>}
                  </React.Fragment>;
                })}
              </Grid>
            </section>
            <section className="ct-capture-report__section">
              <Content component="h3">센터 접속 정보</Content>
              <Grid hasGutter>
                {services.map((kind) => {
                  const id = "capture-report-" + kind;
                  const service = draft.services[kind];
                  const name = REPORT_SERVICES[kind].name;
                  const usesCcvm = service.endpoint.source === "ccvm";
                  const mold = draft.services.mold.endpoint;
                  const target = usesCcvm ? { ...service.endpoint, address: draft.ccvmIp || (mold.source === "ip" ? mold.address : "") }
                    : service.endpoint;
                  return <React.Fragment key={kind}>
                    <GridItem sm={4}><AddressField id={id} label={name} target={target} defaultPort={REPORT_SERVICES[kind].port}
                      onChange={usesCcvm ? undefined : (endpoint) => updateService(kind, { ...service, endpoint })} /></GridItem>
                    <GridItem sm={4}><Field id={id + "-username"} label={name + " ID"} value={service.account.username}
                      onChange={(username) => updateService(kind, { ...service, account: { ...service.account, username } })} required /></GridItem>
                    <GridItem sm={4}><PasswordField id={id} label={name + " 비밀번호"}
                      account={service.account} onChange={(account) => updateService(kind, { ...service, account })} /></GridItem>
                  </React.Fragment>;
                })}
              </Grid>
            </section>
          </>}
          <details className="ct-capture-report__details ct-capture-report__advanced">
            <summary>고급 설정</summary>
            <div className="ct-capture-report__section">
              <Grid hasGutter>
                <GridItem sm={6}><FormGroup label="보고서 설정 방식" fieldId="capture-report-source">
                  <FormSelect id="capture-report-source" value={source} onChange={(_, value) => setSource(value)}>
                    <FormSelectOption value="form" label="새로 입력" />
                    <FormSelectOption value="existing" label="기존 site.json 사용" />
                  </FormSelect>
                </FormGroup></GridItem>
                <GridItem sm={6}><Field id="capture-report-operator" label="작업자" maxLength={50} value={draft.operator}
                  placeholder={source === "existing" ? "생략하면 site.json의 작업자 사용" : undefined}
                  onChange={(value) => update("operator", value)} /></GridItem>
                <GridItem sm={6}><Field id="capture-report-directory" label="호스트 보고서 저장 경로" value={draft.directory}
                  onChange={(value) => update("directory", value)} required /></GridItem>
                {source === "form" && <>
                  <GridItem sm={6}><Field id="capture-report-timeout" label="기본 응답 제한 시간(초)" type="number" min={3} max={300}
                    value={draft.timeoutSeconds} onChange={(value) => update("timeoutSeconds", value)} required /></GridItem>
                  <GridItem><Checkbox id="capture-report-common-tls" label="모든 대상의 신뢰되지 않은 HTTPS 인증서 허용"
                    isChecked={allTargetsAllowTls} onChange={(_, checked) => updateTls(checked)} /></GridItem>
                  <GridItem><Checkbox id="capture-report-detail" label="센터 및 호스트 상세 화면 캡처"
                    isChecked={draft.details} onChange={(_, checked) => update("details", checked)} /></GridItem>
                  {(draft.details || draft.services.wall.endpoint.source === "ccvm") &&
                    <GridItem sm={6}><Field id="capture-report-ccvm" label="CCVM IP 재지정" placeholder="생략하면 Mold 주소 사용"
                      value={draft.ccvmIp} onChange={(value) => update("ccvmIp", value)} /></GridItem>}
                  {draft.details && draft.hosts.length > 1 && <GridItem sm={6}>
                    <FormGroup label="CCVM에 접속할 Cube 호스트" fieldId="capture-report-master" isRequired>
                      <FormSelect id="capture-report-master" value={String(draft.masterHost)}
                        onChange={(_, value) => update("masterHost", Number(value))}>
                        {draft.hosts.map((host, index) => <FormSelectOption key={index} value={String(index)}
                          label={host.endpoint.name || "Cube " + (index + 1)} />)}
                      </FormSelect>
                    </FormGroup>
                  </GridItem>}
                </>}
              </Grid>
              {source === "form" && <>
                <details className="ct-capture-report__details">
                  <summary>Cube 접속 설정</summary>
                  {hostCount > 0 && draft.sharedHostAccount && <AccountOptions id="capture-report-common" account={draft.cockpit}
                    onChange={(account) => update("cockpit", account)} />}
                  {draft.hosts.map((host, index) => {
                    const id = "capture-report-cube-" + (index + 1);
                    return <details key={id} className="ct-capture-report__details">
                      <summary>{host.endpoint.name || "Cube " + (index + 1)}</summary>
                      <EndpointOptions id={id} target={host.endpoint} defaultPort="19090" defaultIp={profile?.hosts[index]?.ablecube} cockpitTarget
                        onChange={(endpoint) => updateHost(index, { ...host, endpoint })} />
                      {!draft.sharedHostAccount && <AccountOptions id={id} account={host.account}
                        onChange={(account) => updateHost(index, { ...host, account })} />}
                    </details>;
                  })}
                </details>
                <details className="ct-capture-report__details">
                  <summary>센터 접속 설정</summary>
                  {services.map((kind) => {
                    const id = "capture-report-" + kind;
                    const service = draft.services[kind];
                    return <details className="ct-capture-report__details" key={kind}>
                      <summary>{REPORT_SERVICES[kind].name}</summary>
                      <EndpointOptions id={id} target={service.endpoint} defaultPort={REPORT_SERVICES[kind].port}
                        defaultIp={kind === "glue" ? undefined : profile?.ccvmIp}
                        allowCcvm={kind === "wall"} onChange={(endpoint) => updateService(kind, { ...service, endpoint })} />
                      <AccountOptions id={id} account={service.account} showUsername={false}
                        onChange={(account) => updateService(kind, { ...service, account })} />
                      {kind === "wall" && draft.details && <details className="ct-capture-report__details">
                        <summary>Wall 상세 대시보드</summary>
                        <Grid hasGutter>
                          {WALL_DASHBOARDS.map((key) => <GridItem sm={6} key={key}>
                            <Field id={id + "-" + key} label={key + " 대시보드 경로"} placeholder="/d/UID/이름" value={draft.dashboards[key] ?? ""}
                              onChange={(value) => update("dashboards", { ...draft.dashboards, [key]: value })} />
                          </GridItem>)}
                          <GridItem sm={6}><Field id={id + "-vm-group"} label="VM 그룹" value={draft.vmGroup}
                            onChange={(value) => update("vmGroup", value)} /></GridItem>
                        </Grid>
                      </details>}
                    </details>;
                  })}
                </details>
              </>}
              {source === "form" && <details className="ct-capture-report__details">
                <summary>추가 증빙</summary>
                {draft.evidence.map((entry, index) => {
                  const id = "capture-report-evidence-" + index;
                  const updateEntry = (next: typeof entry) => update("evidence", draft.evidence.map((item, i) => i === index ? next : item));
                  return <Grid key={id} hasGutter>
                    <GridItem sm={6}><FormGroup label="검증 분류" fieldId={id + "-category"}>
                      <FormSelect id={id + "-category"} value={entry.category}
                        onChange={(_, value) => updateEntry({ ...entry, category: value as typeof entry.category })}>
                        {REPORT_EVIDENCE_CATEGORIES.map((category) => <FormSelectOption key={category} value={category} label={category} />)}
                      </FormSelect>
                    </FormGroup></GridItem>
                    <GridItem sm={6}><Field id={id + "-name"} label="검증 내용" value={entry.name} maxLength={84}
                      onChange={(name) => updateEntry({ ...entry, name })} required /></GridItem>
                    <GridItem sm={6}><Field id={id + "-png"} label="호스트 PNG 경로" value={entry.png}
                      onChange={(png) => updateEntry({ ...entry, png })} required /></GridItem>
                    <GridItem sm={6}><Field id={id + "-note"} label="비고" value={entry.note} maxLength={100}
                      onChange={(note) => updateEntry({ ...entry, note })} /></GridItem>
                    <GridItem><Button variant="link" onClick={() => update("evidence", draft.evidence.filter((_, i) => i !== index))}>증빙 제거</Button></GridItem>
                  </Grid>;
                })}
                <Button variant="secondary" onClick={() => update("evidence", [...draft.evidence, {
                  category: REPORT_EVIDENCE_CATEGORIES[0], name: "", png: "", note: "",
                }])}>증빙 추가</Button>
              </details>}
            </div>
          </details>
        </fieldset>
      </Form>}
    </ModalBody>
    <ModalFooter>
      {!report && <Button type="submit" form="capture-report-form" isLoading={busy}
        isDisabled={busy || (source === "form" && (profile === undefined || !!hostError))}>보고서 생성</Button>}
      <Button variant="link" onClick={onClose} isDisabled={busy}>닫기</Button>
    </ModalFooter>
  </Modal>;
}
