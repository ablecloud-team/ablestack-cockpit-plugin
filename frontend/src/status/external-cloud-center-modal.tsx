import React from "react";
import { Alert, Button, Checkbox, Content, Form, FormGroup, Modal, ModalBody, ModalFooter, ModalHeader, TextInput } from "@patternfly/react-core";
import { fetchDeployUrl, updateCloudCenterConfig, type CloudCenterConfig } from "../services/api/deploy-status";

interface Props {
  mode: "settings" | "registration";
  config?: CloudCenterConfig;
  onClose: () => void;
  onSaved: () => void;
}

export default function ExternalCloudCenterModal({ mode, config, onClose, onSaved }: Props) {
  const registration = mode === "registration";
  const title = registration ? "기존 Mold에 클러스터 등록" : "기존 클라우드센터 연결";
  const [name, setName] = React.useState(config?.name ?? "");
  const [url, setUrl] = React.useState(config?.url ?? "");
  const [confirmed, setConfirmed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [link, setLink] = React.useState("");

  React.useEffect(() => {
    if (!registration) return;
    let active = true;
    fetchDeployUrl("cloudCenter").then((value) => {
      if (active) setLink(value);
    }).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : String(reason));
    });
    return () => { active = false; };
  }, [registration]);

  const save = async (useLocal = false) => {
    setBusy(true);
    setError("");
    try {
      await updateCloudCenterConfig(useLocal ? { action: "set-local" } : registration
        ? { action: "confirm-registration", url, confirmed }
        : { action: "set-external", url, name });
      onSaved();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal isOpen variant="medium" aria-label={title} onClose={busy ? undefined : onClose}>
      <ModalHeader title={title} />
      <ModalBody>
        {registration ? (
          <Content>
            <Content component="p">기존 Mold의 Zone에 이 클러스터를 별도로 추가하고, 이 클러스터의 호스트와 기본 스토리지를 등록하세요.</Content>
            {link && <Button component="a" variant="link" isInline href={link} target="_blank" rel="noopener noreferrer">기존 클라우드센터 열기</Button>}
            <Checkbox id="external-cloud-center-registered" label="기존 Mold에서 이 클러스터의 등록을 확인했습니다."
              isChecked={confirmed} isDisabled={busy} onChange={(_, value) => setConfirmed(value)} />
          </Content>
        ) : (
          <Form>
            <FormGroup label="기존 클라우드센터 HTTPS 주소" fieldId="external-cloud-center-url" isRequired>
              <TextInput id="external-cloud-center-url" type="url" placeholder="https://mold.example.com:18443"
                value={url} isDisabled={busy} onChange={(_, value) => setUrl(value)} />
            </FormGroup>
            <FormGroup label="운영 클러스터 이름" fieldId="external-cloud-center-name">
              <TextInput id="external-cloud-center-name" value={name} maxLength={80}
                isDisabled={busy} onChange={(_, value) => setName(value)} />
            </FormGroup>
          </Form>
        )}
        {error && <Alert isInline variant="danger" title={error} />}
      </ModalBody>
      <ModalFooter>
        <Button onClick={() => save()} isLoading={busy}
          isDisabled={busy || (registration ? !link || !confirmed : !url.trim())}>
          {registration ? "등록 완료" : "기존 클라우드센터 연결"}
        </Button>
        {!registration && config?.mode === "external" && (
          <Button variant="secondary" isDisabled={busy} onClick={() => save(true)}>로컬 CCVM 사용</Button>
        )}
        <Button variant="link" isDisabled={busy} onClick={onClose}>닫기</Button>
      </ModalFooter>
    </Modal>
  );
}
