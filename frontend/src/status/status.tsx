import React from "react";

import {
    PageSection,
    PageSectionVariants,
    Alert, Button, Card, CardBody, CardHeader, CardTitle, Checkbox, Flex, FlexItem, Title,
} from "@patternfly/react-core";
import { Gallery } from "@patternfly/react-core/dist/esm/layouts/Gallery";

import CloudClusterStatus from "../cards/cloud-cluster-status.tsx";
import CloudVmStatus from "../cards/cloud-vm-status.tsx";
import { InfoGrid, InfoItem, StatusCardHeading } from "../cards/status-card-layout";
import GfsDiskStatus from "../cards/gfs-disk-status.tsx";
import GfsResourceStatus from "../cards/gfs-resource-status.tsx";
import StorageClusterStatus from "../cards/storage-cluster-status.tsx";
import StorageVmStatus from "../cards/storage-vm-status.tsx";
import ConfirmActionModal from "../components/common/ConfirmActionModal.tsx";
import { bootstrapCCVM } from "../services/api/cloud-vm-deploy.ts";
import {
    DEPLOY_STATUS_FALLBACK,
    fetchDeployUrl,
    hasExternalGfsStorage,
    supportsExistingCloudCenter,
    type DeployStatusData,
    type DeployUrlOption,
} from "../services/api/deploy-status.ts";
import CloudVmDeployWizardModal from "../wizard/cloud-vm-deploy-wizard.tsx";
import ClusterConfigPrepareWizardModal from "../wizard/cluster-config-prepare-wizard.tsx";
import GfsStorageConfigureWizardModal from "../wizard/gfs-storage-configure-wizard.tsx";
import MonitoringCenterWizardModal from "../wizard/monitoring-center-wizard.tsx";
import StorageVmDeployWizardModal from "../wizard/storage-vm-deploy-wizard.tsx";

import { fetchVersionUpdateLog } from "../services/api/version-update.ts";
import AblestackUpdateModal from "./ablestack-update-modal.tsx";
import AllInOneControlModal from "./all-in-one-control-modal.tsx";
import CloudResourceConfigureModal from "./cloud-resource-configure-modal.tsx";
import ExternalCloudCenterModal from "./external-cloud-center-modal.tsx";
import ConfigFileDownloadModal from "./config-file-download-modal.tsx";
import CaptureReportModal from "./capture-report-modal.tsx";
import DeploymentOverview, { isDeploymentComplete } from "./deployment-overview.tsx";
import LicenseManagementModal from "./license-management-modal.tsx";
import TaskProgress from "../components/common/TaskProgress";
import VmBackupModal from "./vm-backup-modal";
import SharedStorageModal from "./shared-storage-modal";
import LocalStorageModal from "./local-storage-modal";
import SharedWallModal from "./shared-wall-modal";
import PowerflexStatus from "../cards/powerflex-status";
import { requestCubeApi } from "../services/api/client";
import { fetchCurrentHostname } from "../services/host";
import SecurityEvidenceModal from "./security-evidence-modal.tsx";
import SecurityPatchModal from "./security-patch-modal.tsx";
import SystemManagementDialogs, { type SystemManagementAction } from "./system-management-dialogs";

import "./status.scss";

type DeployClusterType =
    | "powerflex"
    | "ablestack-hci"
    | "ablestack-vm"
    | "ablestack-standalone"
    | "ablestack-hci-filesystem";

interface StorageReconfigurePlan {
    fsid: string;
    targets: string[];
}

function ExternalCenterCard({ kind, owner }: { kind: "cluster" | "vm"; owner: string }) {
    const vm = kind === "vm";
    return <Card className="ct-status-card">
        <CardHeader className="ct-status-card__header">
            <CardTitle><StatusCardHeading
              title={vm ? "클라우드센터 가상머신 상태" : "호스트 클러스터 상태"}
              subtitle={vm ? "Cloud Center VM" : "Host Cluster"} tone={vm ? "cloud-vm" : "cloud"} />
            </CardTitle>
        </CardHeader>
        <CardBody>
            <InfoGrid>
                <InfoItem label="운영 클러스터" full>{owner}</InfoItem>
                <InfoItem label="관리 안내" full>이 항목의 상태 조회와 제어는 운영 클러스터에서 진행합니다.</InfoItem>
            </InfoGrid>
        </CardBody>
    </Card>;
}

export default function StatusPage() {
    const [backupOpen, setBackupOpen] = React.useState(false);
    const [sharedOpen, setSharedOpen] = React.useState(false);
    const [localStorageOpen, setLocalStorageOpen] = React.useState(false);
    const [gfsInventory, setGfsInventory] = React.useState<'gfs' | 'rbd' | 'external-gfs'>('gfs');
    const [hostname, setHostname] = React.useState("");
    const [centerKind, setCenterKind] = React.useState<'scvm' | 'ccvm'>('ccvm');
    React.useEffect(() => { fetchCurrentHostname().then(setHostname).catch(() => undefined); }, []);
    const [isClusterWizardOpen, setIsClusterWizardOpen] = React.useState(false);
    const [storageVmDeployMode, setStorageVmDeployMode] = React.useState<"initial" | "fresh" | "restore-unavailable" | null>(null);
    const [isStorageVmRecoveryRequested, setStorageVmRecoveryRequested] = React.useState(false);
    const [isCloudVmWizardOpen, setIsCloudVmWizardOpen] = React.useState(false);
    const [externalCenterModal, setExternalCenterModal] = React.useState<"settings" | "registration" | null>(null);
    const [sharedWallMode, setSharedWallMode] = React.useState<"owner" | "join" | null>(null);
    const [monitoringDialog, setMonitoringDialog] = React.useState<"confirm-reconfigure" | "wizard" | null>(null);
    const [isGfsWizardOpen, setIsGfsWizardOpen] = React.useState(false);
    const [isConfigFileDownloadOpen, setIsConfigFileDownloadOpen] = React.useState(false);
    const [isCaptureReportOpen, setIsCaptureReportOpen] = React.useState(false);
    const [isLicenseManagementOpen, setIsLicenseManagementOpen] = React.useState(false);
    const [isAllInOneControlOpen, setIsAllInOneControlOpen] = React.useState(false);
    const [isSecurityPatchOpen, setIsSecurityPatchOpen] = React.useState(false);
    const [isAblestackUpdateOpen, setIsAblestackUpdateOpen] = React.useState(false);
    React.useEffect(() => {
        let disposed = false;
        void fetchVersionUpdateLog("all").then(({ job }) => {
            if (disposed || !job) return;
            const seen = sessionStorage.getItem("ablestack-os-update-seen");
            if (seen !== `${job.id}:${job.state}`) setIsAblestackUpdateOpen(true);
        }).catch(() => { /* The update panel can still load logs when opened manually. */ });
        return () => { disposed = true; };
    }, []);
    const [isSecurityEvidenceOpen, setIsSecurityEvidenceOpen] = React.useState(false);
    const [systemManagementAction, setSystemManagementAction] = React.useState<SystemManagementAction | null>(null);
    const [isHostClusterReady, setIsHostClusterReady] = React.useState(false);
    const [isCloudResourceOpen, setIsCloudResourceOpen] = React.useState(false);
    const [isCloudCenterConfigureOpen, setIsCloudCenterConfigureOpen] = React.useState(false);
    const [isCloudCenterConfiguring, setIsCloudCenterConfiguring] = React.useState(false);
    const [isCloudCenterConfigured, setIsCloudCenterConfigured] = React.useState(false);
    const [cloudCenterConfigureError, setCloudCenterConfigureError] = React.useState("");
    const [storageReconfigurePlan, setStorageReconfigurePlan] = React.useState<StorageReconfigurePlan | null>(null);
    const [isCheckingStorageReconfigure, setIsCheckingStorageReconfigure] = React.useState(false);
    const [isStorageReconfigureConfirmed, setIsStorageReconfigureConfirmed] = React.useState(false);
    const [deployStatus, setDeployStatus] = React.useState<DeployStatusData>(DEPLOY_STATUS_FALLBACK);
    const externalCenter = deployStatus.cloudCenter?.mode === "external" ? deployStatus.cloudCenter : undefined;
    const [storageMaintenanceActive, setStorageMaintenanceActive] = React.useState(false);
    const [observedCloudVmStatus, setObservedCloudVmStatus] = React.useState("");
    const [observedGfsClusterStatus, setObservedGfsClusterStatus] = React.useState<string>();
    const [actionNotice, setActionNotice] = React.useState("");
    const [centerLink, setCenterLink] = React.useState<{ url: string; title: string } | null>(null);
    const actionRequest = React.useRef(0);
    const [statusRefreshKey, setStatusRefreshKey] = React.useState(0);
    const [overviewRefreshKey, setOverviewRefreshKey] = React.useState(0);
    const deploymentComplete = isDeploymentComplete(deployStatus);

    const refreshDeployOverview = React.useCallback(() => {
        setStorageMaintenanceActive(false);
        setObservedCloudVmStatus("");
        setObservedGfsClusterStatus(undefined);
        setStatusRefreshKey((current) => current + 1);
    }, []);

    const refreshAfterStorageVmAction = React.useCallback(() => setOverviewRefreshKey((current) => current + 1), []);
    const dismissStorageVmRecoveryRequest = React.useCallback(() => setStorageVmRecoveryRequested(false), []);

    const openAllInOneControl = React.useCallback(() => {
        if (deployStatus.raw.licenseStatus.toLowerCase() !== "true") {
            setActionNotice("라이선스 등록을 완료한 뒤 올인원 제어를 사용할 수 있습니다.");
            setIsLicenseManagementOpen(true);
            return;
        }

        setIsAllInOneControlOpen(true);
    }, [deployStatus.raw.licenseStatus]);

    const openCenterUrl = async (option: DeployUrlOption, title: string) => {
        const request = actionRequest.current;
        setActionNotice(`${title} 상태를 확인하고 있습니다.`);

        try {
            const targetUrl = await fetchDeployUrl(option);
            if (request !== actionRequest.current) return;

            const centerWindow = window.open(targetUrl, "_blank");
            if (centerWindow) {
                centerWindow.opener = null;
                setActionNotice("");
            } else {
                setActionNotice("브라우저에서 새 탭을 자동으로 열지 못했습니다. 아래 링크로 연결할 수 있습니다.");
                setCenterLink({ url: targetUrl, title });
            }
        } catch (error) {
            if (request !== actionRequest.current) return;
            const message = error instanceof Error ? error.message : `${title} 주소 조회에 실패했습니다.`;
            setActionNotice(option === "cloudCenter" ? message.replace(/\s*\n\s*/g, " ") : message);
        }
    };

    const closeCloudCenterConfigure = () => {
        if (isCloudCenterConfiguring || isCheckingStorageReconfigure) return;
        setIsCloudCenterConfigureOpen(false);
        setIsCloudCenterConfigured(false);
        setCloudCenterConfigureError("");
        setStorageReconfigurePlan(null);
        setIsStorageReconfigureConfirmed(false);
    };

    const configureCloudCenter = async (reconfigureFsid?: string) => {
        setIsCloudCenterConfiguring(true);
        setCloudCenterConfigureError("");
        setStorageReconfigurePlan(null);
        setIsStorageReconfigureConfirmed(false);

        try {
            if (centerKind === 'ccvm') await bootstrapCCVM();
            else await requestCubeApi('/api/v1/cube/scvm/bootstrap', {
                method: 'POST',
                body: { run_script: true, ...(reconfigureFsid === undefined ? {} : { reconfigure_fsid: reconfigureFsid }) },
                maxTimeSeconds: 7800,
            });
            setIsCloudCenterConfigured(true);
            refreshDeployOverview();
        } catch (error) {
            setCloudCenterConfigureError(
                error instanceof Error ? error.message : `${centerKind === 'scvm' ? '스토리지센터' : '클라우드센터'} 구성에 실패했습니다.`
            );
        } finally {
            setIsCloudCenterConfiguring(false);
        }
    };

    const confirmCenterConfiguration = async () => {
        if (storageReconfigurePlan) {
            if (isStorageReconfigureConfirmed) await configureCloudCenter(storageReconfigurePlan.fsid);
            return;
        }
        if (centerKind !== 'scvm' || !cloudCenterConfigureError || deployStatus.osType === 'powerflex') {
            await configureCloudCenter();
            return;
        }

        setIsCheckingStorageReconfigure(true);
        try {
            const plan = await requestCubeApi<StorageReconfigurePlan>('/api/v1/cube/scvm/reconfigure-plan');
            if (typeof plan.fsid !== 'string' || !Array.isArray(plan.targets)) {
                throw new Error('Glue 재구성 대상을 확인하지 못했습니다.');
            }
            if (plan.fsid) setStorageReconfigurePlan(plan);
            else await configureCloudCenter('');
        } catch (error) {
            const reason = error instanceof Error ? error.message : 'Glue 재구성 대상을 확인하지 못했습니다.';
            setCloudCenterConfigureError(`${reason}\n자세한 내용은 /var/log/scvm_bootstrap.log에서 확인해 주세요.`);
        } finally {
            setIsCheckingStorageReconfigure(false);
        }
    };

    const handleDeployAction = (action: string) => {
        actionRequest.current += 1;
        setActionNotice("");
        setCenterLink(null);

        switch (action) {
        // 다중 호스트의 사전 구성 검증 정비 후 올인원 진입 경로를 복원합니다.
        // case "open_deploy_run":
        //     openAllInOneControl();
        //     break;
        case "manage_license":
            setIsLicenseManagementOpen(true);
            break;
        case "download_config_file":
            setIsConfigFileDownloadOpen(true);
            break;
        case "generate_capture_report":
            setIsCaptureReportOpen(true);
            break;
        case "auto_shutdown_system":
        case "remove_cube_host":
        case "update_glue_config":
        case "change_ssh_port":
        case "update_monitoring_config":
            setSystemManagementAction(action);
            break;
        case "prepare_cluster_config":
            setIsClusterWizardOpen(true);
            break;
        case "deploy_storage_vm":
            setStorageVmDeployMode("initial");
            break;
        case "recover_storage_vm":
            setStorageVmRecoveryRequested(true);
            break;
        case "redeploy_storage_vm":
            setStorageVmDeployMode("fresh");
            break;
        case "configure_storage_vm":
            setCenterKind('scvm');
            setCloudCenterConfigureError("");
            setIsCloudCenterConfigured(false);
            setIsCloudCenterConfigureOpen(true);
            break;
        case "configure_hci_shared_file":
            setSharedOpen(true);
            break;
        case "configure_gfs_storage":
            setGfsInventory('gfs');
            setIsGfsWizardOpen(true);
            break;
        case "add_hci_gfs_storage":
            setGfsInventory('external-gfs');
            setIsGfsWizardOpen(true);
            break;
        case "configure_storage_cluster":
        case "open_storage_center":
            openCenterUrl("storageCenter", "스토리지센터 연결");
            break;
        case "deploy_cloud_vm":
            setIsCloudVmWizardOpen(true);
            break;
        case "configure_external_cloud_center":
            setExternalCenterModal("settings");
            break;
        case "register_external_cloud_center":
            setExternalCenterModal(externalCenter?.url ? "registration" : "settings");
            break;
        case "configure_cloud_vm":
            setCenterKind('ccvm');
            setCloudCenterConfigureError("");
            setIsCloudCenterConfigured(false);
            setIsCloudCenterConfigureOpen(true);
            break;
        case "configure_cloud_cluster":
        case "open_cloud_center":
            openCenterUrl("cloudCenter", "클라우드센터 연결");
            break;
        case "configure_cloud_resource":
            setIsCloudResourceOpen(true);
            break;
        case "configure_monitoring":
        case "reconfigure_monitoring":
            if (externalCenter) setSharedWallMode("join");
            else setMonitoringDialog(action === "reconfigure_monitoring" ? "confirm-reconfigure" : "wizard");
            break;
        case "register_shared_wall":
            setSharedWallMode("owner");
            break;
        case "open_monitoring_center":
            openCenterUrl("wallCenter", "모니터링센터 연결");
            break;
        case "configure_local_storage":
            setLocalStorageOpen(true);
            break;
        case "run_security_patch":
            setIsSecurityPatchOpen(true);
            break;
        case "ablestack_update":
            setIsAblestackUpdateOpen(true);
            break;
        case "security_evidence":
            setIsSecurityEvidenceOpen(true);
            break;
        default:
            setActionNotice(`${action} 작업은 아직 화면 액션에 연결되어 있지 않습니다.`);
        }
    };

    const renderDashboardCards = () => {
        const osType = deployStatus.osType;
        const isKnownProduct = [
            "ablestack-hci",
            "ablestack-hci-filesystem",
            "powerflex",
            "ablestack-vm",
            "ablestack-standalone",
        ].includes(osType);
        const cards: React.ReactElement[] = [];
        const isLicenseRegistered = deployStatus.raw.licenseStatus.toLowerCase() === "true";
        const isClusterPrepared = deployStatus.raw.clusterConfigStatus.toLowerCase() === "true";

        if (!isKnownProduct || !isLicenseRegistered || !isClusterPrepared) {
            return null;
        }
        const owner = externalCenter?.name || externalCenter?.url || "기존 Mold";
        const cloudClusterCard = externalCenter && osType !== "ablestack-vm"
            ? <ExternalCenterCard key="cloud-cluster" kind="cluster" owner={owner} />
            : <CloudClusterStatus key="cloud-cluster" pollingEnabled={deployStatus.polling.cloudCluster.enabled}
                readOnly={Boolean(externalCenter)} existingCenterOwner={externalCenter ? owner : undefined}
                onReadyChange={setIsHostClusterReady} />;
        const cloudVmCard = externalCenter
            ? <ExternalCenterCard key="cloud-vm" kind="vm" owner={owner} />
            : <CloudVmStatus key="cloud-vm" pollingEnabled={deployStatus.polling.cloudVm.enabled}
                onVmStatusChange={setObservedCloudVmStatus} />;

        if (osType === "ablestack-vm") {
            cards.push(
                <GfsResourceStatus
                  key="gfs-resource"
                  title="스토리지 클러스터 상태"
                  pollingEnabled={deployStatus.polling.gfsResource.enabled}
                  onClusterStatusChange={setObservedGfsClusterStatus}
                />
            );
            cards.push(cloudClusterCard);
            cards.push(<GfsDiskStatus key="gfs-disk" pollingEnabled={deployStatus.polling.gfsDisk.enabled} />);
            cards.push(cloudVmCard);
        } else if (osType === "ablestack-standalone") {
            cards.push(cloudVmCard);
        } else if (osType === "ablestack-hci-filesystem") {
            cards.push(
                <StorageClusterStatus
                  key="storage-cluster"
                  pollingEnabled={deployStatus.polling.storageCluster.enabled}
                  onMaintenanceChange={setStorageMaintenanceActive}
                />
            );
            cards.push(cloudClusterCard);
            cards.push(
                <StorageVmStatus
                  key="storage-vm"
                  pollingEnabled={deployStatus.polling.storageVm.enabled}
                  onDeploy={(restoreUnavailable) => setStorageVmDeployMode(restoreUnavailable ? "restore-unavailable" : "fresh")}
                  recoveryRequested={isStorageVmRecoveryRequested}
                  fullRedeployPending={deployStatus.raw.storageVmRedeployPending}
                  onRecoveryOpened={dismissStorageVmRecoveryRequest}
                  onStatusChange={refreshAfterStorageVmAction}
                />
            );
            cards.push(cloudVmCard);
            cards.push(<GfsResourceStatus key="gfs-resource" pollingEnabled={deployStatus.polling.gfsResource.enabled} />);
            cards.push(<GfsDiskStatus key="gfs-disk" pollingEnabled={deployStatus.polling.gfsDisk.enabled} />);
        } else {
            cards.push(
                osType === 'powerflex' ? <PowerflexStatus key="powerflex" /> : <StorageClusterStatus
                  key="storage-cluster"
                  pollingEnabled={deployStatus.polling.storageCluster.enabled}
                  onMaintenanceChange={setStorageMaintenanceActive}
                  externalGfs={hasExternalGfsStorage(deployStatus) ? {
                      resourcePolling: deployStatus.polling.gfsResource.enabled,
                      diskPolling: deployStatus.polling.gfsDisk.enabled,
                  } : undefined}
                />
            );
            cards.push(cloudClusterCard);
            cards.push(
                <StorageVmStatus
                  key="storage-vm"
                  pollingEnabled={deployStatus.polling.storageVm.enabled}
                  onDeploy={(restoreUnavailable) => setStorageVmDeployMode(restoreUnavailable ? "restore-unavailable" : "fresh")}
                  recoveryRequested={isStorageVmRecoveryRequested}
                  fullRedeployPending={deployStatus.raw.storageVmRedeployPending}
                  onRecoveryOpened={dismissStorageVmRecoveryRequest}
                  onStatusChange={refreshAfterStorageVmAction}
                />
            );
            cards.push(cloudVmCard);
        }

        if (cards.length === 0) {
            return null;
        }

        return (
            <PageSection className="ct-status-context">
                <Gallery
                  key={statusRefreshKey}
                  hasGutter
                  className="ct-system-status"
                >
                    {cards}
                </Gallery>
            </PageSection>
        );
    };

    return (
        <>
            <PageSection>
                <Flex alignItems={{ default: 'alignItemsCenter' }}>
                    <FlexItem flex={{ default: 'flex_1' }}><Title headingLevel="h1">ABLESTACK Cube <small>{hostname}</small></Title></FlexItem>
                    <Button variant="link" onClick={() => setIsLicenseManagementOpen(true)}>라이선스 관리</Button>
                    <Button variant="secondary" onClick={refreshDeployOverview}>상태 새로고침</Button>
                    {!externalCenter && <Button variant="link" onClick={() => setBackupOpen(true)}>백업·복원</Button>}
                </Flex>
                <TaskProgress hideSucceeded />
            </PageSection>
            <PageSection
              variant={PageSectionVariants.default}
              className="ct-status-deploy-overview"
            >
                <details className="ct-deploy-details" open={!deploymentComplete}>
                <summary>{deploymentComplete ? "ABLESTACK 클러스터 요약" : "구성 및 배포 단계"}</summary>
                <DeploymentOverview
                  key={`deploy-overview-${statusRefreshKey}-${overviewRefreshKey}`}
                  mode="ribbon"
                  onAction={handleDeployAction}
                  onOpenDeployRun={openAllInOneControl}
                  onStatusChange={setDeployStatus}
                  isHostClusterReady={isHostClusterReady}
                  storageMaintenanceActive={storageMaintenanceActive}
                  observedCloudVmStatus={observedCloudVmStatus}
                  observedGfsClusterStatus={observedGfsClusterStatus}
                />
                </details>
            </PageSection>

            {actionNotice && (
                <PageSection
                  variant={PageSectionVariants.default}
                  className="ct-status-notice-section"
                >
                    <div className="ct-status-action-notice" role="status">
                        {actionNotice}
                        {centerLink && (
                            <div>
                                <Button component="a" variant="link" isInline href={centerLink.url}
                                  target="_blank" rel="noopener noreferrer">
                                    {centerLink.title} 열기
                                </Button>
                            </div>
                        )}
                    </div>
                </PageSection>
            )}

            {renderDashboardCards()}

            <SystemManagementDialogs
              action={systemManagementAction}
              onClose={() => setSystemManagementAction(null)}
              onStatusChanged={refreshDeployOverview}
            />

            <ClusterConfigPrepareWizardModal
              isOpen={isClusterWizardOpen}
              onClose={() => setIsClusterWizardOpen(false)}
              onCompleted={refreshDeployOverview}
            />

            <StorageVmDeployWizardModal
              isOpen={storageVmDeployMode !== null}
              usesExistingCenter={Boolean(externalCenter)}
              missingOnly={storageVmDeployMode === "fresh" || storageVmDeployMode === "restore-unavailable"}
              joinExistingCluster={(storageVmDeployMode === "fresh" || storageVmDeployMode === "restore-unavailable") &&
                  deployStatus.raw.storageVmBootstrapStatus.toLowerCase() === "true" && deployStatus.osType !== "powerflex"}
              restoreUnavailable={storageVmDeployMode === "restore-unavailable"}
              onClose={() => { setStorageVmDeployMode(null); refreshDeployOverview(); }}
            />

            <CloudVmDeployWizardModal
              isOpen={isCloudVmWizardOpen && !externalCenter}
              onClose={() => setIsCloudVmWizardOpen(false)}
              onCompleted={refreshDeployOverview}
              clusterType={deployStatus.osType as DeployClusterType}
              onUseExternal={supportsExistingCloudCenter(deployStatus.osType) ? () => {
                  setIsCloudVmWizardOpen(false);
                  setExternalCenterModal("settings");
              } : undefined}
            />
            {externalCenterModal && <ExternalCloudCenterModal mode={externalCenterModal} config={deployStatus.cloudCenter}
              onClose={() => setExternalCenterModal(null)} onSaved={() => {
                  setExternalCenterModal(null);
                  refreshDeployOverview();
              }} />}

            <ConfirmActionModal
              isOpen={isCloudCenterConfigureOpen}
              title={centerKind === 'scvm' ? "스토리지센터 구성" : "클라우드센터 구성"}
              message={isCloudCenterConfiguring
                  ? <><p>구성 작업을 진행하고 있습니다.</p><TaskProgress /></>
                  : isCheckingStorageReconfigure
                      ? "전체 호스트와 SCVM의 Glue 재구성 대상을 확인하고 있습니다."
                      : storageReconfigurePlan
                          ? <>
                              <p>아래 노드에서 FSID <strong>{storageReconfigurePlan.fsid}</strong>에 해당하는 Glue 클러스터와 설정을 삭제한 뒤 다시 구성합니다.</p>
                              <p>{storageReconfigurePlan.targets.join(', ')}</p>
                              <Checkbox id="storage-reconfigure-confirm" label="삭제할 FSID와 대상 노드를 확인했습니다."
                                isChecked={isStorageReconfigureConfirmed}
                                onChange={(_, checked) => setIsStorageReconfigureConfirmed(checked)} />
                          </>
                          : cloudCenterConfigureError ? null
                              : (centerKind === 'scvm' ? "스토리지센터를 구성하시겠습니까?" : "클라우드센터를 구성하시겠습니까?")}
              confirmLabel={cloudCenterConfigureError ? "다시 구성" : "구성"}
              confirmDisabled={Boolean(storageReconfigurePlan) && !isStorageReconfigureConfirmed}
              isSubmitting={isCloudCenterConfiguring || isCheckingStorageReconfigure}
              isCompleted={isCloudCenterConfigured}
              completedMessage={centerKind === 'scvm' ? "스토리지센터 구성이 완료되었습니다." : "클라우드센터 구성이 완료되었습니다."}
              errorMessage={cloudCenterConfigureError && !storageReconfigurePlan && !isCheckingStorageReconfigure &&
                cloudCenterConfigureError.split('\n').map((line, index) => <div key={index}>{line}</div>)}
              onClose={closeCloudCenterConfigure}
              onConfirm={confirmCenterConfiguration}
            />

            <ConfirmActionModal
              isOpen={monitoringDialog === "confirm-reconfigure" && !externalCenter}
              title="모니터링센터 다시 구성 확인"
              message={
                  <Alert isInline variant="warning" title="재구성 시 기존 모니터링 수집 데이터가 초기화될 수 있습니다.">
                      확인을 누르면 모니터링센터 구성 마법사가 열립니다.
                  </Alert>
              }
              confirmLabel="확인"
              onClose={() => setMonitoringDialog(null)}
              onConfirm={() => setMonitoringDialog("wizard")}
            />
            <MonitoringCenterWizardModal
              isOpen={monitoringDialog === "wizard" && !externalCenter}
              onClose={() => setMonitoringDialog(null)}
              onCompleted={refreshDeployOverview}
              clusterType={deployStatus.osType as DeployClusterType}
            />
            {sharedWallMode && <SharedWallModal owner={sharedWallMode === "owner"}
              onClose={() => setSharedWallMode(null)} onCompleted={refreshDeployOverview} />}

            <GfsStorageConfigureWizardModal
              diskInventoryAction={gfsInventory}
              isOpen={isGfsWizardOpen}
              onClose={() => setIsGfsWizardOpen(false)}
              onCompleted={refreshDeployOverview}
            />

            <ConfigFileDownloadModal
              isOpen={isConfigFileDownloadOpen}
              onClose={() => setIsConfigFileDownloadOpen(false)}
            />
            {isCaptureReportOpen && <CaptureReportModal
              clusterType={deployStatus.osType}
              onClose={() => setIsCaptureReportOpen(false)}
            />}
            <VmBackupModal isOpen={backupOpen && !externalCenter} onClose={() => setBackupOpen(false)} />
            <LocalStorageModal isOpen={localStorageOpen} onClose={() => setLocalStorageOpen(false)} onCompleted={refreshDeployOverview} />
            <SharedStorageModal isOpen={sharedOpen} onClose={() => setSharedOpen(false)} onReady={() => {
                setSharedOpen(false); setGfsInventory('rbd'); setIsGfsWizardOpen(true);
            }} />

            <LicenseManagementModal
              isOpen={isLicenseManagementOpen}
              onClose={() => { setIsLicenseManagementOpen(false); refreshDeployOverview(); }}
            />

            {/* 다중 호스트 사전 구성 검증 정비 전까지 올인원 화면 진입 중단.
            <AllInOneControlModal
              isOpen={isAllInOneControlOpen}
              onClose={() => setIsAllInOneControlOpen(false)}
              deployStatus={deployStatus}
              onStarted={setActionNotice}
              onCompleted={refreshDeployOverview}
            />
            */}

            <SecurityPatchModal
              isOpen={isSecurityPatchOpen}
              onClose={() => setIsSecurityPatchOpen(false)}
              onCompleted={() => {
                  refreshDeployOverview();
              }}
            />

            <SecurityEvidenceModal
              isOpen={isSecurityEvidenceOpen}
              onClose={() => setIsSecurityEvidenceOpen(false)}
              onCompleted={setActionNotice}
              clusterType={deployStatus.osType as DeployClusterType}
            />

            <AblestackUpdateModal
              isOpen={isAblestackUpdateOpen}
              onClose={() => setIsAblestackUpdateOpen(false)}
              onCompleted={setActionNotice}
            />

            <CloudResourceConfigureModal
              isOpen={isCloudResourceOpen}
              onClose={() => setIsCloudResourceOpen(false)}
              onCompleted={(message) => {
                  setActionNotice(message);
                  refreshDeployOverview();
              }}
            />
        </>
    );
}
