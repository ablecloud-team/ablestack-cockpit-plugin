import React from "react";

import SshPortChangeModal from "../cards/ssh-port-change-modal";
import ActionProgressModal, { type ActionProgressPhase } from "../components/common/ActionProgressModal";
import CheckedConfirmActionModal from "../components/common/CheckedConfirmActionModal";
import ConfirmActionModal from "../components/common/ConfirmActionModal";
import SelectActionModal from "../components/common/SelectActionModal";
import { listGfsHosts, removeClusterHost, runAutoShutdownStep, type GfsHost } from "../services/api/card-actions";
import { controlCloudCenterVm, updateCloudCenterMonitoringConfig } from "../services/api/cloud-cluster-status";
import { runSecurityPatch } from "../services/api/security-patch";
import { updateGlueConfigAllHosts, updateStorageClusterMaintenanceMode } from "../services/api/storage-cluster-status";

export type SystemManagementAction =
  | "auto_shutdown_system"
  | "remove_cube_host"
  | "update_glue_config"
  | "change_ssh_port"
  | "update_monitoring_config";

interface SystemManagementDialogsProps {
  action: SystemManagementAction | null;
  onClose: () => void;
  onStatusChanged: () => void;
}

const HOST_REMOVAL_TITLE = "Cube 호스트 제거";
const GLUE_CONFIG_UPDATE_TITLE = "전체 호스트 Glue 설정 업데이트";
const MONITORING_CONFIG_UPDATE_TITLE = "모니터링센터 수집 정보 업데이트";

export default function SystemManagementDialogs({ action, onClose, onStatusChanged }: SystemManagementDialogsProps) {
  const [hosts, setHosts] = React.useState<GfsHost[] | null>(null);
  const [progress, setProgress] = React.useState<{
    title: string;
    phase: ActionProgressPhase;
    message: string;
  } | null>(null);

  React.useEffect(() => {
    if (action !== "remove_cube_host") return;

    let active = true;
    listGfsHosts().then((clusterHosts) => {
      if (active) setHosts(clusterHosts);
    }).catch((error: unknown) => {
      if (active) {
        setProgress({
          title: HOST_REMOVAL_TITLE,
          phase: "error",
          message: error instanceof Error ? error.message : "클러스터 호스트 목록 조회에 실패했습니다.",
        });
      }
    });
    return () => { active = false; };
  }, [action]);

  const closeConfirmation = () => {
    setHosts(null);
    onClose();
  };

  const runAction = async (
    title: string,
    runningMessage: string,
    successMessage: string,
    request: () => Promise<unknown>,
  ) => {
    closeConfirmation();
    setProgress({ title, phase: "running", message: runningMessage });
    try {
      await request();
      setProgress({ title, phase: "success", message: successMessage });
    } catch (error) {
      setProgress({
        title,
        phase: "error",
        message: error instanceof Error ? error.message : "요청을 처리하지 못했습니다.",
      });
    }
  };

  const confirmGlueUpdate = () => runAction(
    GLUE_CONFIG_UPDATE_TITLE,
    "전체 호스트 Glue 설정 업데이트를 진행하고 있습니다.",
    "전체 호스트 Glue 설정 업데이트가 완료되었습니다.",
    updateGlueConfigAllHosts,
  );

  const confirmMonitoringUpdate = () => runAction(
    MONITORING_CONFIG_UPDATE_TITLE,
    "모니터링센터 수집 정보를 업데이트하고 있습니다.",
    "모니터링센터 수집 정보 업데이트가 완료되었습니다.",
    async () => {
      await updateCloudCenterMonitoringConfig();
      onStatusChanged();
    },
  );

  const confirmSshPortChange = (beforePort: string, afterPort: string) => runAction(
    "SSH 포트 변경",
    `SSH 포트를 ${beforePort}에서 ${afterPort}(으)로 변경하고 있습니다.`,
    `SSH 포트를 ${afterPort}(으)로 변경했습니다.`,
    async () => {
      await runSecurityPatch({
        targets: ["all"],
        sshUser: "root",
        sshPort: Number(beforePort),
        dryRun: false,
        portChangeOnly: true,
        newPort: Number(afterPort),
      });
      onStatusChanged();
    },
  );

  const confirmAutoShutdown = async () => {
    closeConfirmation();
    const title = "전체 시스템 종료 절차";
    setProgress({ title, phase: "running", message: "클라우드센터VM을 정지하고 있습니다." });
    try {
      await controlCloudCenterVm("stop");
      setProgress({ title, phase: "running", message: "스토리지 클러스터를 유지보수 모드로 전환하고 있습니다." });
      await updateStorageClusterMaintenanceMode("set", "auto_shutdown");
      setProgress({ title, phase: "running", message: "마운트를 확인하고 스토리지센터VM을 정지하고 있습니다." });
      await runAutoShutdownStep("check_mount");
      await runAutoShutdownStep("stop_scvms");
      setProgress({ title, phase: "running", message: "전체 호스트 종료를 요청하고 있습니다." });
      await runAutoShutdownStep("shutdown_hosts");
      setProgress({ title, phase: "success", message: "전체 호스트에 종료 요청을 전송했습니다." });
    } catch (error) {
      setProgress({
        title,
        phase: "error",
        message: error instanceof Error ? error.message : "전체 시스템 종료 절차에 실패했습니다.",
      });
    }
  };

  const confirmRemoveHost = async (hostname: string) => {
    closeConfirmation();
    const title = HOST_REMOVAL_TITLE;
    setProgress({ title, phase: "running", message: `${hostname} 호스트 제거 Job을 시작하고 있습니다.` });
    try {
      await removeClusterHost(hostname, (message) => {
        setProgress({ title, phase: "running", message });
      });
      onStatusChanged();
      setProgress({ title, phase: "success", message: `${hostname} 호스트 설정과 클러스터 프로파일을 정리했습니다.` });
    } catch (error) {
      setProgress({
        title,
        phase: "error",
        message: error instanceof Error ? error.message : "Cube 호스트 제거에 실패했습니다.",
      });
    }
  };

  const isRemovingHost = action === "remove_cube_host";
  const isLoadingHosts = isRemovingHost && hosts === null && progress === null;

  return (
    <>
      <ConfirmActionModal
        isOpen={action === "update_glue_config" && progress === null}
        title={GLUE_CONFIG_UPDATE_TITLE}
        message="전체 호스트 Glue 설정 업데이트를 진행하시겠습니까?"
        onClose={closeConfirmation}
        onConfirm={confirmGlueUpdate}
      />
      <ConfirmActionModal
        isOpen={action === "update_monitoring_config" && progress === null}
        title={MONITORING_CONFIG_UPDATE_TITLE}
        message="모니터링센터 수집 정보를 업데이트하시겠습니까?"
        onClose={closeConfirmation}
        onConfirm={confirmMonitoringUpdate}
      />
      <SshPortChangeModal
        isOpen={action === "change_ssh_port" && progress === null}
        onClose={closeConfirmation}
        onConfirm={confirmSshPortChange}
      />
      <CheckedConfirmActionModal
        isOpen={action === "auto_shutdown_system" && progress === null}
        title="전체 시스템 종료 절차 실행"
        message="전체 시스템을 '종료' 하시겠습니까?"
        warning="사전에 각 호스트에 Mount된 볼륨을 작업 수행자가 직접 해제해야 합니다. 해제 후, 아래 볼륨 마운트 해제 확인을 체크하여 계속 진행합니다."
        checkLabel="볼륨 마운트 해제 확인"
        onClose={closeConfirmation}
        onConfirm={confirmAutoShutdown}
      />
      <SelectActionModal
        isOpen={isRemovingHost && hosts !== null && progress === null}
        title={HOST_REMOVAL_TITLE}
        message="사전 정리를 완료한 호스트를 선택해 주세요. 해당 호스트의 설정과 클러스터 프로파일을 정리합니다."
        selectLabel="호스트"
        options={(hosts ?? []).map((host) => ({
          value: host.hostname,
          label: host.address ? `${host.hostname} (${host.address})` : host.hostname,
        }))}
        warning="실행 중인 가상머신 이전, 클라우드 호스트 등록 해제, Glue 데이터 이동과 해당 SCVM의 데몬 제거를 먼저 완료해야 합니다. 현재 접속한 호스트는 제거할 수 없습니다."
        checkLabel="가상머신·클라우드 등록·스토리지 정리를 완료했고 호스트 설정 초기화에 동의합니다."
        confirmLabel="호스트 제거"
        onClose={closeConfirmation}
        onConfirm={confirmRemoveHost}
      />
      <ActionProgressModal
        isOpen={progress !== null || isLoadingHosts}
        title={progress?.title ?? HOST_REMOVAL_TITLE}
        phase={progress?.phase ?? "running"}
        message={progress?.message ?? "클러스터 호스트 목록을 불러오고 있습니다."}
        onClose={() => {
          setProgress(null);
          closeConfirmation();
        }}
      />
    </>
  );
}
