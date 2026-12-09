import React from "react";
import {
  Alert, Button, Checkbox, Content, Form, FormGroup, FormSelect, FormSelectOption, Grid, GridItem,
  Modal, ModalBody, ModalFooter, ModalHeader, TextInput,
} from "@patternfly/react-core";
import {
  REPORT_EVIDENCE_CATEGORIES, REPORT_HOST_COUNTS, REPORT_SELECTORS, REPORT_SERVICES, WALL_DASHBOARDS,
  buildCaptureReport, buildExistingCaptureReport, captureReportDownload, createReportDraft, generateCaptureReport,
  reportHost, reportServices, type CaptureReportResult, type ReportAccount, type ReportDeployment,
  type ReportDraft, type ReportEndpoint, type ReportHost,
} from "../services/api/capture-report";
import "./capture-report-modal.scss";

type InputOptions = {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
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
    <TextInput id={id} type={type} value={value} onChange={(_, next) => onChange(next)}
      autoComplete={type === "password" ? "new-password" : "off"} {...options} />
  </FormGroup>;
}

function AccountFields({ id, account, onChange }: {
  id: string; account: ReportAccount; onChange: (account: ReportAccount) => void;
}) {
  return <Grid hasGutter>
    <GridItem sm={6}><Field id={id + "-username"} label="사용자 이름" value={account.username}
      onChange={(username) => onChange({ ...account, username })} required /></GridItem>
    <GridItem sm={6}>{account.usePasswordEnv
      ? <Field id={id + "-password-env"} label="비밀번호 환경 변수 이름" value={account.passwordEnv}
        placeholder="CUBE_REPORT_PASSWORD" onChange={(passwordEnv) => onChange({ ...account, passwordEnv })} required />
      : <Field id={id + "-password"} label="비밀번호" type="password" value={account.password}
        onChange={(password) => onChange({ ...account, password })} required />}
    </GridItem>
    <GridItem><Checkbox id={id + "-use-password-env"} label="비밀번호 환경 변수 사용"
      description={account.usePasswordEnv ? "보고서 실행 프로세스에 전달되는 환경 변수의 이름을 입력하세요." : undefined}
      isChecked={account.usePasswordEnv} onChange={(_, usePasswordEnv) => onChange({ ...account, usePasswordEnv })} /></GridItem>
  </Grid>;
}

function EndpointFields({ id, target, onChange, defaultPort, allowCcvm = false, cockpitTarget = false }: {
  id: string;
  target: ReportEndpoint;
  onChange: (endpoint: ReportEndpoint) => void;
  defaultPort: string;
  allowCcvm?: boolean;
  cockpitTarget?: boolean;
}) {
  const update = <K extends keyof ReportEndpoint>(key: K, value: ReportEndpoint[K]) => onChange({ ...target, [key]: value });
  const byUrl = target.source === "url";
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
            onChange={(_, source) => onChange({ ...target, source: source as ReportEndpoint["source"], address: "" })}>
            {allowCcvm && <FormSelectOption value="ccvm" label="CCVM 기본 주소 사용" />}
            <FormSelectOption value="ip" label="IP와 포트 지정" />
            <FormSelectOption value="url" label="전체 URL 지정" />
          </FormSelect>
        </FormGroup>
      </GridItem>
      {target.source !== "ccvm" && <GridItem sm={byUrl ? 12 : 8}>
        <Field id={id + "-address"} label={byUrl ? "접속 URL" : "IP 주소"} value={target.address}
          placeholder={byUrl ? "https://192.0.2.10:" + defaultPort + "/" : "192.0.2.10"}
          onChange={(value) => update("address", value)} required />
      </GridItem>}
      {!byUrl && <GridItem sm={4}>
        <Field id={id + "-port"} label="포트" type="number" min={1} max={65535} value={target.port}
          placeholder={defaultPort} onChange={(value) => update("port", value)} />
      </GridItem>}
      <GridItem>
        <Checkbox id={id + "-tls"} label="이 대상의 신뢰되지 않은 TLS 인증서 허용" isChecked={target.allowUntrustedTls}
          onChange={(_, checked) => update("allowUntrustedTls", checked)} />
      </GridItem>
    </Grid>
    <details className="ct-capture-report__details">
      <summary>접속 고급 설정</summary>
      <Grid hasGutter>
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
    </details>
  </>;
}

export default function CaptureReportModal({ clusterType, onClose }: { clusterType: string; onClose: () => void }) {
  const [draft, setDraft] = React.useState(() => createReportDraft(clusterType));
  const [source, setSource] = React.useState("form");
  const [sitePath, setSitePath] = React.useState("");
  const [hostCount, setHostCount] = React.useState(() => String(draft.hosts.length));
  const [report, setReport] = React.useState<CaptureReportResult | null>(null);
  const [href, setHref] = React.useState("");
  const [error, setError] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const hostCounts = REPORT_HOST_COUNTS[draft.deployment];

  React.useEffect(() => () => { if (href) URL.revokeObjectURL(href); }, [href]);

  const update = <K extends keyof ReportDraft>(key: K, value: ReportDraft[K]) => setDraft((previous) => ({ ...previous, [key]: value }));
  const resizeHosts = (value: string) => {
    setHostCount(value);
    const count = Number(value);
    if (!/^\d+$/.test(value) || count < hostCounts.minimum || count > hostCounts.maximum) return;
    setDraft((previous) => ({
      ...previous, hosts: Array.from({ length: count }, (_, index) => previous.hosts[index] ?? reportHost(index, previous.allowUntrustedTls)),
      masterHost: previous.masterHost < count ? previous.masterHost : 0,
    }));
  };
  const changeDeployment = (deployment: ReportDeployment) => {
    const untouched = draft.hosts.length === hostCounts.initial
      && draft.hosts.every(({ endpoint, account }, index) =>
        !endpoint.address && endpoint.name === reportHost(index).endpoint.name && !account.password && !account.passwordEnv);
    const { minimum, maximum, initial } = REPORT_HOST_COUNTS[deployment];
    const count = untouched ? initial : Math.min(maximum, Math.max(minimum, draft.hosts.length));
    setHostCount(String(count));
    setDraft((previous) => ({
      ...previous, deployment, hosts: Array.from({ length: count }, (_, index) => previous.hosts[index] ?? reportHost(index, previous.allowUntrustedTls)),
      masterHost: previous.masterHost < count ? previous.masterHost : 0,
    }));
  };

  const activeTargets = [...draft.hosts, ...reportServices(draft.deployment).map((kind) => draft.services[kind])];
  const allowedTargets = activeTargets.filter(({ endpoint }) => endpoint.allowUntrustedTls).length;
  const allTargetsAllowTls = allowedTargets === 0 ? false : allowedTargets === activeTargets.length ? true : null;
  const updateTls = (allowUntrustedTls: boolean) => setDraft((previous) => {
    const change = (target: ReportHost) => ({ ...target, endpoint: { ...target.endpoint, allowUntrustedTls } });
    const { glue, mold, wall } = previous.services;
    return { ...previous, allowUntrustedTls, hosts: previous.hosts.map(change),
      services: { glue: change(glue), mold: change(mold), wall: change(wall) } };
  });

  const clearSecrets = () => setDraft((previous) => ({
    ...previous, cockpit: { ...previous.cockpit, password: "" },
    hosts: previous.hosts.map((host) => ({ ...host, account: { ...host.account, password: "" } })),
    services: {
      glue: { ...previous.services.glue, account: { ...previous.services.glue.account, password: "" } },
      mold: { ...previous.services.mold, account: { ...previous.services.mold.account, password: "" } },
      wall: { ...previous.services.wall, account: { ...previous.services.wall.account, password: "" } },
    },
  }));

  const prepareDownload = async (generated: CaptureReportResult) => {
    setHref(await captureReportDownload(generated));
  };

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy || report) return;
    setError("");
    setBusy(true);
    try {
      if (source === "form" && (!/^\d+$/.test(hostCount) || Number(hostCount) !== draft.hosts.length)) {
        throw new Error("Cube 호스트 수를 확인해 주세요.");
      }
      const request = source === "existing" ? buildExistingCaptureReport(draft.directory, sitePath, draft.operator) : buildCaptureReport(draft);
      const generated = await generateCaptureReport(request);
      clearSecrets();
      setReport(generated);
      await prepareDownload(generated);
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
      await prepareDownload(report);
    } catch {
      setError("PPTX 파일을 읽을 수 없습니다. 호스트의 저장 경로를 확인해 주세요.");
    } finally {
      setBusy(false);
    }
  };

  return <Modal isOpen variant="large" aria-label="구축 결과 보고서 생성" className="ct-capture-report-modal"
    onClose={() => { if (!busy) onClose(); }}>
    <ModalHeader title="구축 결과 보고서 생성" />
    <ModalBody>
      {error && <Alert isInline variant="danger" title={error} />}
      {busy && <Alert isInline variant="info" title={report ? "PPTX 다운로드를 준비하고 있습니다." : "대상 화면을 수집해 보고서를 생성하고 있습니다."} />}
      {report ? <div className="ct-capture-report__section">
        <Alert isInline variant={report.partial ? "warning" : "success"}
          title={report.partial ? "일부 화면 캡처에 실패했습니다. 생성된 보고서에서 결과를 확인할 수 있습니다." : "구축 결과 보고서를 생성했습니다."} />
        <Content component="p">호스트 저장 경로 <code>{report.path}</code></Content>
        {href && <a className="pf-v6-c-button pf-m-primary" href={href} download={report.filename}>PPTX 다운로드</a>}
        {!href && !busy && <Button variant="secondary" onClick={retryDownload}>파일 다시 읽기</Button>}
      </div> : <Form id="capture-report-form" onSubmit={create}>
        <fieldset disabled={busy} className="ct-capture-report__fields">
          <section className="ct-capture-report__section">
            <Content component="h3">보고서 정보</Content>
            <Grid hasGutter>
              <GridItem sm={6}><FormGroup label="보고서 설정 방식" fieldId="capture-report-source">
                <FormSelect id="capture-report-source" value={source} onChange={(_, value) => setSource(value)}>
                  <FormSelectOption value="form" label="새로 입력" />
                  <FormSelectOption value="existing" label="기존 site.json 사용" />
                </FormSelect>
              </FormGroup></GridItem>
              {source === "existing" ? <GridItem sm={6}>
                <Field id="capture-report-site-path" label="호스트 site.json 경로" value={sitePath}
                  placeholder="/var/lib/ablestack/reports/site.json" onChange={setSitePath} required />
              </GridItem> : <GridItem sm={6}><Field id="capture-report-project" label="작업명" maxLength={50} value={draft.project}
                onChange={(value) => update("project", value)} required /></GridItem>}
              <GridItem sm={6}><Field id="capture-report-operator" label="작업자" maxLength={50} value={draft.operator}
                placeholder={source === "existing" ? "생략하면 site.json의 작업자 사용" : undefined}
                onChange={(value) => update("operator", value)} required={source === "form"} /></GridItem>
              <GridItem sm={6}><Field id="capture-report-directory" label="호스트 보고서 저장 경로" value={draft.directory}
                onChange={(value) => update("directory", value)} required /></GridItem>
              {source === "form" && <>
                <GridItem sm={6}>
                  <FormGroup label="구축 유형" fieldId="capture-report-type" isRequired>
                    <FormSelect id="capture-report-type" value={draft.deployment} onChange={(_, value) => changeDeployment(value as ReportDeployment)}>
                      <FormSelectOption value="hci" label="HCI" />
                      <FormSelectOption value="vm" label="VM" />
                      <FormSelectOption value="standalone" label="Standalone" />
                    </FormSelect>
                  </FormGroup>
                </GridItem>
                <GridItem sm={6}><Field id="capture-report-host-count"
                  label={draft.deployment === "standalone" ? "Cube 호스트 수" : `Cube 호스트 수 (최소 ${hostCounts.minimum}대)`}
                  type="number" value={hostCount} min={hostCounts.minimum} max={hostCounts.maximum}
                  readOnly={draft.deployment === "standalone"} onChange={resizeHosts} required /></GridItem>
                <GridItem sm={6}><Field id="capture-report-timeout" label="기본 응답 제한 시간(초)" type="number" min={3} max={300}
                  value={draft.timeoutSeconds} onChange={(value) => update("timeoutSeconds", value)} required /></GridItem>
                <GridItem><Checkbox id="capture-report-common-tls" label="모든 대상의 신뢰되지 않은 HTTPS 인증서 허용"
                  isChecked={allTargetsAllowTls} onChange={(_, checked) => updateTls(checked)} /></GridItem>
                <GridItem><Checkbox id="capture-report-detail" label="센터 및 호스트 상세 화면 캡처"
                  isChecked={draft.details} onChange={(_, checked) => update("details", checked)} /></GridItem>
                {(draft.details || draft.services.wall.endpoint.source === "ccvm") &&
                  <GridItem sm={6}><Field id="capture-report-ccvm" label="CCVM IP" placeholder="생략하면 Mold 주소 사용"
                    value={draft.ccvmIp} onChange={(value) => update("ccvmIp", value)} /></GridItem>}
                {draft.details && draft.hosts.length > 1 && <GridItem sm={6}>
                  <FormGroup label="CCVM에 접속할 Cube 호스트" fieldId="capture-report-master" isRequired>
                    <FormSelect id="capture-report-master" value={String(draft.masterHost)} onChange={(_, value) => update("masterHost", Number(value))}>
                      {draft.hosts.map((host, index) => <FormSelectOption key={index} value={String(index)}
                        label={host.endpoint.name || "Cube " + (index + 1)} />)}
                    </FormSelect>
                  </FormGroup>
                </GridItem>}
              </>}
            </Grid>
          </section>
          {source === "form" && draft.hosts.length > 0 && <section className="ct-capture-report__section">
            <Content component="h3">Cube 호스트</Content>
            {draft.hosts.length > 1 && <Checkbox id="capture-report-common-account" label="모든 Cube 호스트에 같은 계정 사용"
              isChecked={draft.sharedHostAccount} onChange={(_, checked) => update("sharedHostAccount", checked)} />}
            {draft.sharedHostAccount && <AccountFields id="capture-report-common" account={draft.cockpit}
              onChange={(account) => update("cockpit", account)} />}
            {draft.hosts.map((host, index) => {
              const id = "capture-report-cube-" + (index + 1);
              const updateHost = (next: typeof host) => update("hosts", draft.hosts.map((item, i) => i === index ? next : item));
              return <details key={id} open={index === 0} className="ct-capture-report__details">
                <summary>{host.endpoint.name || "Cube " + (index + 1)}</summary>
                <EndpointFields id={id} target={host.endpoint} defaultPort="19090" cockpitTarget
                  onChange={(endpoint) => updateHost({ ...host, endpoint })} />
                {!draft.sharedHostAccount && <AccountFields id={id} account={host.account}
                  onChange={(account) => updateHost({ ...host, account })} />}
              </details>;
            })}
          </section>}
          {source === "form" && <section className="ct-capture-report__section">
            <Content component="h3">센터 접속 정보</Content>
            {reportServices(draft.deployment).map((kind) => {
              const id = "capture-report-" + kind;
              const service = draft.services[kind];
              const updateService = (next: typeof service) => update("services", { ...draft.services, [kind]: next });
              return <details className="ct-capture-report__details" key={kind}>
                <summary>{REPORT_SERVICES[kind].name}</summary>
                <EndpointFields id={id} target={service.endpoint} defaultPort={REPORT_SERVICES[kind].port} allowCcvm={kind === "wall"}
                  onChange={(endpoint) => updateService({ ...service, endpoint })} />
                <AccountFields id={id} account={service.account} onChange={(account) => updateService({ ...service, account })} />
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
          </section>}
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
        </fieldset>
      </Form>}
    </ModalBody>
    <ModalFooter>
      {!report && <Button type="submit" form="capture-report-form" isLoading={busy} isDisabled={busy}>보고서 생성</Button>}
      <Button variant="link" onClick={onClose} isDisabled={busy}>닫기</Button>
    </ModalFooter>
  </Modal>;
}
