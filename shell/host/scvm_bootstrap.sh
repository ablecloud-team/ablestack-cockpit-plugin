#!/usr/bin/env bash
#########################################
#Copyright (c) 2026 ABLECLOUD Co. Ltd.
#########################################
set -Ee -o pipefail
bootstrap_stage='스토리지센터 구성을 준비합니다.'
progress() {
  bootstrap_stage="$*"
  printf '[ABLESTACK-PROGRESS] %s\n' "$bootstrap_stage"
}
trap 'code=$?; printf "[ABLESTACK-PROGRESS] 오류: %s (종료 코드 %s)\n" "$bootstrap_stage" "$code"; exit "$code"' ERR
cluster_host_lines() {
  awk '{sub(/#.*/, "")} NF >= 2 {print}' /etc/hosts
}
progress 'Glue 클러스터 설정 파일을 생성합니다.'
#scvm의 PN-ip를 갖는 host목록 생성
conffile=/root/ceph.conf
imagename="localhost:15000/glue/daemon:Europa"
hosts=$(cluster_host_lines | grep scvm | grep -v mngt | grep -v cn | awk '!seen[$1]++ {print $1}')
scvms=$hosts
allhosts=$(cluster_host_lines | grep -v mngt | grep -v cn | grep -v localhost | awk '!seen[$1]++ {print $1}')
cephadm_user=ablestack-cephadm

if grep -Eq '^[[:space:]]*fsid[[:space:]]*=' /etc/ceph/ceph.conf 2>/dev/null ||
   compgen -G '/var/lib/ceph/????????-????-????-????-????????????' >/dev/null; then
  progress '오류 원인: 기존 Glue 클러스터 설정이 발견되었습니다. 다시 구성에서 삭제 대상을 확인해 주세요.'
  exit 1
fi

progress 'SCVM의 프로세스 모니터링 설정을 확인합니다.'
for host in $scvms; do
  /usr/libexec/ablestack/node-remote "$host" /bin/bash -s <<'PROCESS_EXPORTER'
set -e
base=/usr/share/ablestack/ablestack-wall/process-exporter
if [ -s "$base/scvm_process.yml" ]; then
  cp -p -- "$base/scvm_process.yml" "$base/process.yml"
elif [ ! -s "$base/process.yml" ]; then
  printf '[ABLESTACK-PROGRESS] 오류 원인: %s의 process-exporter 설정 파일(scvm_process.yml, process.yml)이 없습니다.\n' "$(hostname)"
  exit 1
fi
PROCESS_EXPORTER
done

progress 'SCVM의 Glue 자동화용 SSH 계정을 확인합니다.'
for host in $scvms; do
  /usr/libexec/ablestack/node-remote "$host" /bin/bash -s -- "$cephadm_user" <<'CEPHADM_SSH'
set -e
account=$1
# Support SCVMs deployed before their cloud-init seeds provided this account.
test -s /root/.ssh/id_rsa.pub
if ! id -u "$account" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$account"
fi
home=$(getent passwd "$account" | cut -d: -f6)
if [ ! -s "$home/.ssh/authorized_keys" ]; then
  group=$(id -gn "$account")
  install -d -m 0700 -o "$account" -g "$group" "$home/.ssh"
  install -m 0600 -o "$account" -g "$group" /root/.ssh/id_rsa.pub "$home/.ssh/authorized_keys"
  restorecon -R "$home/.ssh"
fi
policy="/etc/sudoers.d/90-$account"
rule="$account ALL=(ALL) NOPASSWD:ALL"
if ! printf '%s\n' "$rule" | cmp -s - "$policy"; then
  temporary=$(mktemp "${policy}.XXXXXX")
  trap 'rm -f -- "$temporary"' EXIT
  printf '%s\n' "$rule" > "$temporary"
  chmod 0440 "$temporary"
  visudo -cf "$temporary"
  mv -f -- "$temporary" "$policy"
fi

# Validate the policy without a PAM session or a privilege transition in Cube Agent.
if ! visudo -c >/dev/null; then
  printf '[ABLESTACK-PROGRESS] 오류 원인: %s의 Glue 자동화 계정 sudoers 설정을 확인할 수 없습니다.\n' "$(hostname)"
  exit 1
fi
CEPHADM_SSH
done

echo "[global]" > "$conffile"
echo -n -e "\tmon_host = " >> "$conffile"
for host in $hosts
do
  echo -n "[v2:$host:3300/0,v1:$host:6789/0], " >> "$conffile"
done
echo >> "$conffile"
echo -n -e "\tmon host = " >> "$conffile"
for host in $hosts
do
  echo -n "[v2:$host:3300/0,v1:$host:6789/0], " >> "$conffile"
done
echo  >> "$conffile"
echo -e "\tcontainer_image = $imagename" >> "$conffile"
echo -e "\tmgr/cephadm/container_image_base = $imagename" >> "$conffile"
echo >> "$conffile"
sed -i 's/, $//' "$conffile"

# podman registry container start
progress '컨테이너 이미지 저장소를 시작합니다.'
podman start registry

#container image id추출
image=$(/bin/podman inspect --format {{.ID}},{{.RepoDigests}} $imagename | cut -d "," -f 2 | sed 's/\[//' | sed 's/]//' )
progress 'Glue 클러스터를 초기화합니다. 모니터·관리자·대시보드 서비스를 배포합니다.'
cephadm --image "$image" bootstrap \
        --initial-dashboard-user ablestack \
        --initial-dashboard-password password \
        --ssl-dashboard-port 18443 \
        --ssh-user "$cephadm_user" \
        --ssh-private-key /root/.ssh/id_rsa \
        --ssh-public-key /root/.ssh/id_rsa.pub \
        --no-minimize-config \
        --skip-pull \
        --skip-monitoring-stack \
        --allow-overwrite \
        --mon-ip "$(cluster_host_lines | awk '{for (i=2; i<=NF; i++) if ($i == "scvm") {print $1; exit}}')" \
        --cluster-network "$(cluster_host_lines | awk '{for (i=2; i<=NF; i++) if ($i == "cn-scvm") {print $1; exit}}' | cut -d '.' -f 1-3).0/24" \
        --config "$conffile"
progress '스토리지 성능 및 모니터링 컨테이너 설정을 적용합니다.'
        ceph config set global container_image $image
        ceph config set global mgr/cephadm/container_image_base $image
        ceph config set client rbd_cache_policy writeback
        ceph config set client rbd_cache_size 4294967296
        ceph config set client rbd_cache_max_dirty 3221225472
        ceph config set client rbd_cache_target_dirty 2147483648
        ceph config set client rbd_cache_max_dirty_age 5.0
        ceph config set osd bluefs_sync_write true
        ceph config set osd bluefs_buffered_io true
        ceph config set osd bluestore_prefer_deferred_size 0
        ceph config set osd bluestore_prefer_deferred_size_ssd 65536
        ceph config set osd bluestore_prefer_deferred_size_hdd 65536
        ceph config set osd bluestore_deferred_batch_ops 0
        ceph config set osd bluestore_deferred_batch_ops_ssd 16
        ceph config set osd bluestore_deferred_batch_ops_hdd 16
        ceph config set osd osd_memory_target 2684354560
        ceph config set osd osd_memory_target_autotune false
        ceph config set osd bluestore_throttle_bytes 67108864
        ceph config set osd bluestore_throttle_deferred_bytes 134217728
        ceph config set osd osd_client_message_cap 256
        ceph config set osd bluestore_sync_submit_transaction false
        ceph config set osd ms_dispatch_throttle_bytes 104857600
        ceph config set osd bluestore_cache_autotune true
        ceph config set osd osd_memory_base 805306368
        ceph config set osd osd_memory_cache_min 134217728
        ceph config set mgr mgr/cephadm/container_image_alertmanager localhost:15000/prom/alertmanager:Europa
        ceph config set mgr mgr/cephadm/container_image_grafana localhost:15000/grafana/grafana:Europa
        ceph config set mgr mgr/cephadm/container_image_node_exporter localhost:15000/prom/node-exporter:Europa
        ceph config set mgr mgr/cephadm/container_image_prometheus localhost:15000/prom/prometheus:Europa
        ceph config set mgr mgr/cephadm/container_image_loki localhost:15000/grafana/loki:Europa
        ceph config set mgr mgr/cephadm/container_image_promtail localhost:15000/grafana/promtail:Europa
        ceph config set mgr mgr/cephadm/container_image_nvmeof localhost:15000/glue/nvmeof:Europa
        ceph config set mgr mgr/cephadm/container_image_keepalived localhost:15000/glue/keepalived:2.2.4
        ceph config set mgr mgr/cephadm/container_image_haproxy localhost:15000/glue/haproxy:2.3


#crontab<<EOF
#* * * * * /usr/local/bin/ipcorrector
#EOF
#sed -e '/mon host/d' /etc/ceph/ceph.conf | sed -e 's/mon_host/mon host/' > /etc/ceph/ceph.conf_
progress 'Glue 설정 파일과 인증 정보를 클러스터 노드에 전달합니다.'
grep fsid /etc/ceph/ceph.conf >> /root/ceph.conf
sed -e '/mon_host/d' /root/ceph.conf > /etc/ceph/ceph.conf_
cp /etc/ceph/ceph.conf_ /etc/ceph/ceph.conf
for host in $allhosts
do
  /usr/libexec/ablestack/node-copy -o StrictHostKeyChecking=no /etc/ceph/* $host:/etc/ceph/
done
for host in $hosts
do
  /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host rm -rf /root/bootstrap.sh
done

for host in $scvms
do
  /usr/libexec/ablestack/node-remote $host "(crontab -l 2>/dev/null; echo \"* * * * * /usr/local/bin/ipcorrector\") | crontab -"
done

progress 'Glue 모니터를 배치하고 스토리지 호스트를 등록합니다.'
ceph orch apply mon --placement=3

for host in $scvms
do
  progress "스토리지 호스트를 등록합니다: $host"
  ceph orch host add "$(cluster_host_lines | awk -v address="$host" '$1 == address {print $2; exit}')" "$host"
done

progress '스토리지 대시보드의 관리 주소와 접근 설정을 적용합니다.'
for mgr in $(ceph orch ps |grep mgr |awk {'print $1'} | sed 's/mgr\.//')
do
  scvm=$(echo $mgr | sed 's/\..*//')
  ip=$(cluster_host_lines | awk -v name="$scvm-mngt" '{for (i=2; i<=NF; i++) if ($i == name) {print $1; exit}}')
  ceph config set mgr mgr/dashboard/$mgr/server_addr $ip
done

ceph mgr module disable dashboard
ceph mgr module enable dashboard

ceph config set mon mon_warn_on_insecure_global_id_reclaim_allowed false

progress 'Glue Exporter 서비스 배포를 요청합니다.'
for service in ceph-exporter node-exporter
do
  printf 'Glue Exporter 서비스 배포 요청: %s\n' "$service"
  ceph orch apply "$service"
done

for service in prometheus grafana alertmanager
do
  progress "Glue 모니터링 서비스를 scvm1에 배포하도록 요청합니다: $service"
  ceph orch apply "$service" --placement="1 scvm1"
done

progress '호스트 모니터링 서비스를 시작합니다.'
for host in $hosts
do
  /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host systemctl enable --now node-exporter
  /usr/libexec/ablestack/node-remote -o StrictHostKeyChecking=no $host systemctl enable --now process-exporter
done

progress '스토리지센터 구성이 완료되었습니다.'
exit
