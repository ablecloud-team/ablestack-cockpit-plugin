#!/usr/bin/python3
"""Extend an existing Cube CA and synchronize cluster membership."""
import argparse
import copy
import fcntl
import ipaddress
import json
import os
import re
import socket
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile

sys.path.insert(0, "/usr/libexec/ablestack/node-agent")
import cluster_enrollment as enrollment
import node_setup as setup
import provision


def write_json(path, value, mode=0o600):
    setup.atomic_write(path, (json.dumps(value, indent=2) + "\n").encode(), mode)


def profile_identity(profile):
    """Compare the values used by host addition, regardless of JSON key order."""
    cluster = profile["clusterConfig"]
    return (enrollment.cluster_layout(profile), cluster.get("ccvm"), cluster.get("mngtNic"),
            cluster.get("pcsCluster"), str(cluster.get("iscsi_storage", "false")).lower())


def expanded_profile(installed, uploaded, row, pcs_address, name):
    """Use the issuer's current profile, preserving its non-membership properties."""
    if row["hostname"] != name or pcs_address not in (row.get("ablecube"), row.get("ablecubePn")):
        raise ValueError("추가 호스트의 PCS 주소와 호스트 정보를 확인해 주세요.")
    ipaddress.IPv4Address(pcs_address)
    result = copy.deepcopy(installed)
    cluster = result["clusterConfig"]
    storage_only_hci = cluster["type"] == "ablestack-hci" and enrollment.uses_existing_center(cluster, cluster["type"])
    original = copy.deepcopy(result)
    old = original["clusterConfig"]
    previous = next((item for item in cluster["hosts"] if item["hostname"] == name), None)
    if previous:
        if cluster.get("addedHost") != name or any(previous.get(key) != value
                                                   for key, value in row.items() if key != "index"):
            raise ValueError("이미 등록된 호스트입니다. 기존 클러스터 정보를 확인해 주세요.")
        old["hosts"] = [item for item in old["hosts"] if item["hostname"] != name]
        old["pcsCluster"] = {key: value for key, value in old["pcsCluster"].items() if value != pcs_address}
    expected = profile_identity(original)
    if profile_identity(uploaded) not in (expected, profile_identity(result)):
        raise ValueError("기존 호스트의 최신 cluster.json을 다시 내려받아 주세요.")
    if not previous:
        index = max(int(item["index"]) for item in old["hosts"]) + 1
        cluster["hosts"].append(dict(row, index=str(index)))
        if not storage_only_hci:
            cluster["pcsCluster"][f"hostname{index}"] = pcs_address
    cluster.update(hostType="add", addedHost=name)
    enrollment.cluster_layout(result)
    return original, result


def update_peer(request, config_dir=setup.CONFIG_DIR, state_dir=setup.STATE_DIR,
                properties_dir=enrollment.PROPERTIES_DIR, firewall=setup.configure_firewall):
    """Expand the live configuration without replacing a peer's identity."""
    name, layout = request["node"], request["manifest"]["layout"]
    current = setup.read_json(config_dir / "agent.json")
    if current.get("enabled") is not True or current.get("node_id") != name:
        raise ValueError("Cannot update an unrelated or disabled Cube agent")
    trusted = request["peers"].get(provision.fingerprint(current["tls"]["cert"]))
    if not trusted or trusted["name"] != name:
        raise ValueError("The active agent certificate differs from the cluster issuer")
    node = next(node for node in layout["inventory"]["nodes"] if node["id"] == name)

    def merge(config, node_id):
        config["nodes"] = {**config.get("nodes", {}), **request["endpoints"]}
        config["peers"] = {**config.get("peers", {}), **request["peers"]}
        aliases = next(item["target_aliases"] for item in layout["inventory"]["nodes"] if item["id"] == node_id)
        config["target_aliases"] = aliases
        return config

    write_json(config_dir / "agent.json", merge(current, node["id"]))
    firewall(setup.read_json(config_dir / "install.json"), config_dir)
    bundles = state_dir / "bundles"
    if name in layout["hosts"]:
        for owned in enrollment.owned_bundles(layout, name):
            path = bundles / owned / "agent.json"
            if path.is_file():
                write_json(path, merge(setup.read_json(path), owned))
        write_json(state_dir / "cluster-enrollment.json", request["manifest"])
        enrollment.save_registration(enrollment.registration_document(name, request["manifest"], bundles),
                                     properties_dir)


def schedule_agent_restart():
    # The caller may be executing inside cube-agent. Return its exit status before restarting.
    subprocess.run(["systemd-run", "--quiet", "--on-active=2s", "/usr/bin/systemctl",
                    "restart", "cube-agent.service"], check=True, timeout=10)


def verify_pcs_network(base, new_address):
    expected = {value for value in base["clusterConfig"]["pcsCluster"].values() if value}
    try:
        result = subprocess.run(["corosync-cmapctl", "nodelist.node"], check=True, capture_output=True,
                                text=True, timeout=10)
        names = re.findall(r"(?m)^nodelist\.node\.\d+\.ring0_addr \(str\) = (\S+)", result.stdout)
        addresses = {socket.gethostbyname(name) for name in names} - {new_address}
        if addresses != expected:
            raise ValueError("기존 Corosync 주소와 cluster.json의 PCS 주소가 일치하지 않습니다.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError("호스트 클러스터 관리 네트워크가 구성되지 않았습니다. " + str(error)) from error


def extend(request, client, *, config_dir=setup.CONFIG_DIR, state_dir=setup.STATE_DIR,
           properties_dir=enrollment.PROPERTIES_DIR, restart=schedule_agent_restart,
           firewall=setup.configure_firewall, verify_network=verify_pcs_network):
    name = enrollment.identifier(request["name"])
    authority, issuer = state_dir / "authority", state_dir / "issuer-bundles"
    if not (authority / "ca.key").is_file() or not issuer.is_dir():
        raise ValueError("기존 클러스터에서 통신 등록 파일을 최초 발급한 호스트를 확인해 주세요.")
    installed = setup.read_json(properties_dir / "cluster.json")
    base, profile = expanded_profile(installed, request["base"], request["host"], request["pcs_address"], name)
    cluster = base["clusterConfig"]
    kind = cluster["type"]
    if kind != "ablestack-hci" or not enrollment.uses_existing_center(cluster, kind):
        verify_network(base, request["pcs_address"])
    old = enrollment.cluster_layout(base)
    layout = enrollment.cluster_layout(profile)
    digest = enrollment.layout_digest(layout)
    manifest = {"digest": digest, "layout": layout}
    current = setup.read_json(state_dir / "cluster-enrollment.json")
    if current.get("digest") not in (enrollment.layout_digest(old), digest):
        raise ValueError("기존 통신 등록 목록과 클러스터 구성 파일이 일치하지 않습니다.")
    old_nodes = [node["id"] for node in old["inventory"]["nodes"]]
    if "ccvm" in old_nodes and enrollment.uses_existing_center(setup.read_json(properties_dir / "ablestack.json"), kind):
        old_nodes.remove("ccvm")
    local = setup.read_json(config_dir / "agent.json")["node_id"]

    for node in old_nodes:
        if node != local:
            client.rpc(node, "health")

    # Transaction data lets a retry reuse the same certificates.
    transaction = state_dir / "cluster-extension.json"
    previous = setup.read_json(transaction)
    installed_digest = enrollment.layout_digest(enrollment.cluster_layout(installed))
    if previous and previous["digest"] not in (digest, installed_digest):
        raise ValueError("완료되지 않은 호스트 추가가 있습니다. 먼저 같은 호스트로 다시 시도해 주세요.")
    write_json(transaction, {"digest": digest})
    pending = setup.private_directory(state_dir / ("extend-" + digest))
    generated = pending / "bundles"
    if not generated.is_dir():
        with tempfile.TemporaryDirectory(dir=pending) as temporary:
            folder = Path(temporary)
            all_nodes = layout["inventory"]["nodes"]
            new_nodes = [node for node in all_nodes if not (issuer / node["id"] / "node.crt").is_file()]
            staged = setup.private_directory(folder / "bundles")
            if new_nodes:
                write_json(folder / "nodes.json", {"nodes": new_nodes})
                provision.issue_bundles(authority, folder / "nodes.json", folder / "new")
            endpoints, peers = {}, {}
            for node in all_nodes:
                node_id = node["id"]
                source = issuer if node not in new_nodes else folder / "new"
                shutil.copytree(source / node_id, staged / node_id, ignore=shutil.ignore_patterns("*.rpm"))
                settings = setup.read_json(staged / node_id / "agent.json")
                endpoints[node_id] = settings["nodes"][node_id]
                peers[provision.fingerprint(staged / node_id / "node.crt")] = {
                    "name": node_id, "role": node["role"]}
            for node in all_nodes:
                config_file = staged / node["id"] / "agent.json"
                settings = setup.read_json(config_file)
                settings.update(nodes=endpoints, peers=peers, target_aliases=node["target_aliases"])
                write_json(config_file, settings)
            staged.rename(generated)

    config = setup.read_json(generated / name / "agent.json")
    peer_update = {"manifest": manifest, "peers": config["peers"], "endpoints": config["nodes"]}
    script = Path(__file__).read_text()
    for node in old_nodes:
        body = dict(peer_update, node=node)
        if node == local:
            update_peer(body, config_dir, state_dir, properties_dir, firewall)
            restart()
        else:
            result = client.execute(node, ["python3", "-c", script, "update-peer"],
                                    stdin=json.dumps(body).encode(), timeout=30)
            if result.returncode:
                raise RuntimeError(node + "의 Cube agent 통신 목록 갱신에 실패했습니다. " +
                                   result.stderr.decode("utf-8", "replace").strip())

    for node in layout["inventory"]["nodes"]:
        node_id = node["id"]
        directory = setup.private_directory(issuer / node_id)
        for filename in enrollment.FILES:
            setup.atomic_write(directory / filename, (generated / node_id / filename).read_bytes())
    write_json(state_dir / "cluster-enrollment.json", manifest)
    write_json(state_dir / "nodes.json", layout["inventory"])
    for host in layout["hosts"]:
        enrollment.save_registration(enrollment.registration_document(host, manifest, issuer), properties_dir)
    return {"profile": profile, "registration": enrollment.registration_document(name, manifest, issuer),
            "previous_nodes": old_nodes}


def request_extension(request):
    # The new host has no agent identity yet. Use the already shared cluster
    # SSH key once to request a certificate from the existing issuer.
    name = enrollment.identifier(request["name"])
    previous = [row for row in request["base"]["clusterConfig"]["hosts"] if row["hostname"] != name]
    issuer = min(previous, key=lambda row: int(row["index"]))
    address = str(ipaddress.IPv4Address(issuer["ablecube"]))
    command = "python3 -c " + shlex.quote(Path(__file__).read_text()) + " extend"
    result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                             "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=accept-new",
                             "-i", "/root/.ssh/id_rsa", "root@" + address, command],
                            input=json.dumps(request).encode(), capture_output=True, timeout=280)
    if result.returncode:
        reason = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError("기존 클러스터 통신 등록 발급 호스트에 연결하여 등록 파일을 발급하지 못했습니다. " + reason)
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("request", "extend", "update-peer"))
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise PermissionError("Administrator access is required")
    incoming = sys.stdin.buffer.read(enrollment.MAX_INPUT + 1)
    if len(incoming) > enrollment.MAX_INPUT:
        raise ValueError("Cluster extension request is too large")
    request = json.loads(incoming)
    if args.action == "request":
        print(json.dumps(request_extension(request)))
        return
    state = setup.private_directory(setup.STATE_DIR)
    with (state / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "extend":
            from client import Client
            print(json.dumps(extend(request, Client())))
        else:
            update_peer(request)
            schedule_agent_restart()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
