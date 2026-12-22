import React from "react";
import {
  Alert, Button, Content, DescriptionList, DescriptionListDescription, DescriptionListGroup,
  DescriptionListTerm, Form, FormGroup, Modal, ModalBody, ModalFooter, ModalHeader, TextInput,
} from "@patternfly/react-core";
import { sharedWall, type SharedWallProfile } from "../services/api/monitoring-config";

type Props = {
  owner: boolean;
  onClose: () => void;
  onCompleted: () => void;
};

const downloadJson = (value: unknown) =>
  "data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(value, null, 2));

function asProfile(value: unknown): SharedWallProfile {
  const profile = value as Partial<SharedWallProfile> | null;
  if (profile?.version !== 1 || typeof profile.name !== "string" || typeof profile.wall !== "string" ||
      !Array.isArray(profile.cube) || !Array.isArray(profile.scvm) ||
      ![...profile.cube, ...profile.scvm].every((item) => typeof item === "string")) {
    throw new Error("Wall 수집 대상 프로필 형식을 확인해 주세요.");
  }
  return profile as SharedWallProfile;
}

export default function SharedWallModal({ owner, onClose, onCompleted }: Props) {
  const [profile, setProfile] = React.useState<SharedWallProfile>();
  const [name, setName] = React.useState("");
  const [receipt, setReceipt] = React.useState<unknown>();
  const [completed, setCompleted] = React.useState(false);
  const [busy, setBusy] = React.useState(!owner);
  const [error, setError] = React.useState("");
  const title = owner ? "모니터링 대상 클러스터 추가" : "모니터링센터 구성";

  React.useEffect(() => {
    if (owner) return;
    let active = true;
    sharedWall<SharedWallProfile>({ action: "list-profile" }).then((value) => {
      if (active) {
        setProfile(value);
        setName(value.name);
      }
    }).catch((reason: Error) => {
      if (active) setError(reason.message);
    }).finally(() => {
      if (active) setBusy(false);
    });
    return () => { active = false; };
  }, [owner]);

  async function readFile(file: File | undefined) {
    setError("");
    if (owner) setProfile(undefined);
    setReceipt(undefined);
    if (!file) return;
    setBusy(true);
    try {
      if (file.size > 64 * 1024) throw new Error("64 KiB 이하의 JSON 파일을 선택해 주세요.");
      const value: unknown = JSON.parse(await file.text());
      if (owner) setProfile(asProfile(value));
      else setReceipt(value);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "JSON 파일을 읽지 못했습니다.");
    } finally {
      setBusy(false);
    }
  }

  async function submit() {
    setError("");
    setBusy(true);
    try {
      const result = await sharedWall<unknown>(owner
        ? { action: "register", profile }
        : { action: "confirm", receipt });
      if (owner) setReceipt(result);
      setCompleted(true);
      onCompleted();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "모니터링센터 등록에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal isOpen variant="medium" aria-label={title} onClose={onClose}>
      <ModalHeader title={title} />
      <ModalBody>
        <Form>
          <Content component="p">
            {owner
              ? "연결할 클러스터의 수집 대상 프로필을 선택하고 관리 IP를 확인해 주세요. 등록 후 수집 상태를 검사합니다."
              : "운영 클러스터의 Cockpit에서 관리 도구의 ‘모니터링 대상 클러스터 추가’를 열어 프로필을 등록하세요. 등록 확인서를 이 화면에 첨부하면 구성이 완료됩니다."}
          </Content>
          {!owner && profile && !completed && (
            <FormGroup label="클러스터 표시 이름" fieldId="shared-wall-name" isRequired>
              <TextInput id="shared-wall-name" value={name} maxLength={80}
                isDisabled={busy} onChange={(_, value) => setName(value)} />
            </FormGroup>
          )}
          {owner && !completed && (
            <FormGroup label="수집 대상 프로필" fieldId="shared-wall-profile" isRequired>
              <input id="shared-wall-profile" type="file" accept=".json,application/json" disabled={busy}
                onChange={(event) => void readFile(event.currentTarget.files?.[0])} />
            </FormGroup>
          )}
          {profile && (
            <DescriptionList>
              {[
                ...(owner ? [["클러스터", profile.name]] : []),
                ["모니터링센터", profile.wall],
                ["Cube 관리 IP", profile.cube.join(", ")],
                ...(profile.scvm.length ? [["SCVM 관리 IP", profile.scvm.join(", ")]] : []),
              ].map(([label, value]) => <DescriptionListGroup key={label}>
                <DescriptionListTerm>{label}</DescriptionListTerm>
                <DescriptionListDescription>{value}</DescriptionListDescription>
              </DescriptionListGroup>)}
            </DescriptionList>
          )}
          {!owner && profile && !completed && (
            <>
              <Button component="a" variant="secondary" isDisabled={busy || !name.trim()}
                href={downloadJson({ ...profile, name: name.trim() })} download="wall-monitoring-profile.json">
                수집 대상 프로필 다운로드
              </Button>
              <FormGroup label="운영 클러스터에서 받은 등록 확인서" fieldId="shared-wall-receipt" isRequired>
                <input id="shared-wall-receipt" type="file" accept=".json,application/json" disabled={busy}
                  onChange={(event) => void readFile(event.currentTarget.files?.[0])} />
              </FormGroup>
            </>
          )}
          {completed && <Alert isInline variant="success" title={owner
            ? "Wall에서 클러스터 지표 수집을 확인했습니다."
            : "기존 모니터링센터 연결이 완료되었습니다."} />}
          {error && <Alert isInline variant="danger" title={error} />}
        </Form>
      </ModalBody>
      <ModalFooter>
        {owner && completed && (
          <Button component="a" href={downloadJson(receipt)} download="wall-monitoring-receipt.json">등록 확인서 다운로드</Button>
        )}
        {!completed && (
          <Button isLoading={busy} isDisabled={busy || (owner ? !profile : !receipt)} onClick={() => void submit()}>
            {owner ? "수집 대상 등록" : "구성 완료"}
          </Button>
        )}
        <Button variant="link" onClick={onClose}>닫기</Button>
      </ModalFooter>
    </Modal>
  );
}
