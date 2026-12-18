"""Check VM identity seeding without running cloud-init, RPM, libvirt, or systemctl."""
import ast
import base64
from configparser import ConfigParser
import importlib.util
import json
import os
from pathlib import Path
import platform
import shlex
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools/node-agent"))
sys.path.insert(0, str(REPO / "python/vm"))
import config
import cluster_enrollment
import node_setup
import provision
from scvm_bonding import GUEST_NICS, bond_profiles, normalize_storage_bonds, passthrough_profile, pci_naming_rules


class CenterImageInputTests(unittest.TestCase):
    def test_fresh_center_writes_inputs_before_generating_image(self):
        for kind in ("scvm", "ccvm"):
            for blocked in (False, True):
                with self.subTest(kind=kind, blocked=blocked), tempfile.TemporaryDirectory() as directory:
                    plugin = Path(directory)
                    target = plugin / "tools/vmconfig" / kind
                    self.assertFalse(target.exists())
                    if blocked:
                        target.parent.mkdir(parents=True)
                        target.touch()
                    inputs = {
                        "hosts": "192.0.2.11 cube1 # $HOSTNAME\n",
                        "id_rsa": "fixture-private-key",
                        "id_rsa.pub": "fixture-public-key",
                    }
                    args = SimpleNamespace(
                        file1=str(target / "hosts"), file2=str(target / "id_rsa"), file3=str(target / "id_rsa.pub"),
                        text1=inputs["hosts"], text2=inputs["id_rsa"], text3=inputs["id_rsa.pub"],
                        hostname=kind, mgmt_ip="192.0.2.31", mgmt_prefix=24, mgmt_gw="192.0.2.1", dns="192.0.2.2",
                        sn_nic=None, pn_ip="198.51.100.31", pn_prefix=24, cn_ip="203.0.113.31", cn_prefix=24,
                        storage_bonds=None, storage_passthrough=False, host_names=["cube1"],
                    )

                    def generate(*command):
                        self.assertEqual(command[-1], kind)
                        for filename, content in inputs.items():
                            self.assertEqual((target / filename).read_text(), content.rstrip("\n") + "\n")
                        self.assertEqual(stat.S_IMODE((target / "id_rsa").stat().st_mode), 0o600)
                        return json.dumps({"code": 200})

                    generator = Mock(side_effect=generate)
                    ablestack = SimpleNamespace(pluginpath=str(plugin), createReturn=lambda **result: json.dumps(result))
                    spec = importlib.util.spec_from_file_location(
                        "center_image", REPO / f"python/vm/create_{kind}_cloudinit.py")
                    module = importlib.util.module_from_spec(spec)
                    with patch.dict(sys.modules, {"ablestack": ablestack, "sh": SimpleNamespace(python3=generator)}), \
                         patch.object(os, "system", return_value=0):
                        spec.loader.exec_module(module)
                        create = getattr(module, f"create{kind.capitalize()}Cloudinit")
                        result = json.loads(create(args))
                    if blocked:
                        self.assertEqual(result["code"], 500)
                        self.assertIn("초기 설정 이미지에 필요한 파일", result["val"])
                        generator.assert_not_called()
                    else:
                        self.assertEqual(result["code"], 200)
                        generator.assert_called_once()


class CloudInitEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ablestack-vm-seed-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "scvm1"
        self.bundle.mkdir()
        (self.bundle / "agent.json").write_text('{"enabled":true,"node_id":"scvm1","listen":"192.0.2.21"}')
        for name in ("ca.crt", "node.crt", "node.key", "ablecube-agent.rpm"):
            (self.bundle / name).write_bytes(("unique-scvm1-" + name).encode())
        self.data = self.root / "user-data"
        self.data.write_text(yaml.safe_dump({"runcmd": [["existing-bootstrap"]], "write_files": []}))
        self.profile = {"clusterConfig": {"type": "ablestack-hci", "hosts": [
            {"index": "1", "hostname": "cube1", "ablecube": "192.0.2.11", "scvmMngt": "192.0.2.21"}],
            "ccvm": {"ip": "192.0.2.31"}}}
        self.plugin = self.root / "plugin"
        properties = self.plugin / "tools/properties"
        properties.mkdir(parents=True)
        (properties / "cluster.json").write_text(json.dumps(self.profile))
        tree = ast.parse((REPO / "tools/cloudinit/gencloudinit.py").read_text())
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "attachNodeAgent")
        namespace = {"sys": sys, "json": json, "yaml": yaml, "base64": base64, "tmpdir": str(self.root), "pluginpath": str(self.plugin)}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "gencloudinit.py", "exec"), namespace)
        self.attach = namespace["attachNodeAgent"]

    def test_unique_identity_and_agent_are_seeded_before_existing_bootstrap(self):
        with patch.object(config, "load_config", return_value={"bootstrap_bundles": {"scvm1": str(self.bundle)}}):
            self.attach("scvm1", "192.0.2.21", "enp1s0")
        data = yaml.safe_load(self.data.read_text())
        files = {Path(item["path"]).name: item for item in data["write_files"]}
        self.assertEqual(set(files), {"agent.json", "ca.crt", "node.crt", "node.key", "ablecube-agent.rpm",
                                      "install.json", "bootstrap-vm.sh", "cluster.json", "scvm1.cube-agent.json"})
        self.assertEqual(base64.b64decode(files["node.key"]["content"]), b"unique-scvm1-node.key")
        self.assertTrue(all(item["owner"] == "root:root" and item["permissions"] == ("0700" if name == "bootstrap-vm.sh" else "0600")
                            for name, item in files.items()))
        self.assertEqual(data["runcmd"][-1], ["existing-bootstrap"])
        staging = "/var/lib/ablestack/cube-agent/enrollment/scvm1"
        self.assertTrue(all(item["path"].startswith(staging + "/") for name, item in files.items()
                            if name not in ("cluster.json", "scvm1.cube-agent.json")))
        self.assertEqual(data["bootcmd"][0], ["install", "-d", "-m", "0700",
                         "/var/lib/ablestack/cube-agent", "/var/lib/ablestack/cube-agent/enrollment", staging])
        self.assertEqual(data["runcmd"][:2], ["set -eu", ["/bin/sh", staging + "/bootstrap-vm.sh", staging]])
        policy = json.loads(base64.b64decode(files["install.json"]["content"]))
        self.assertEqual(policy["management_ip"], "192.0.2.21")
        self.assertTrue(policy["manage_firewall"])
        self.assertIsNone(policy["management_interface"], "NIC rename must not make the VM's management IP invalid")
        registration = json.loads(base64.b64decode(files["scvm1.cube-agent.json"]["content"]))
        self.assertEqual(set(registration["bundles"]), {"scvm1"})
        self.assertNotIn("ca.key", registration["bundles"]["scvm1"])

    def test_missing_enrollment_does_not_reuse_another_vm_identity(self):
        before = self.data.read_bytes()
        with patch.object(config, "load_config", return_value={"bootstrap_bundles": {"scvm1": str(self.bundle)}}):
            with self.assertRaisesRegex(ValueError, "unique"):
                self.attach("scvm2", "192.0.2.22")
        self.assertEqual(self.data.read_bytes(), before)

    def test_wrong_management_ip_is_rejected_before_writing_seed(self):
        before = self.data.read_bytes()
        with patch.object(config, "load_config", return_value={"bootstrap_bundles": {"scvm1": str(self.bundle)}}):
            with self.assertRaisesRegex(ValueError, "management IP"):
                self.attach("scvm1", "192.0.2.99")
        self.assertEqual(self.data.read_bytes(), before)

    def test_host_upgrade_uses_current_packaged_agent_without_changing_vm_keys(self):
        current = self.root / "current-agent.rpm"
        current.write_bytes(b"new-agent-package")
        with patch.object(config, "load_config", return_value={"bootstrap_bundles": {"scvm1": str(self.bundle)}}), \
             patch.object(cluster_enrollment, "VM_RPM", current):
            self.attach("scvm1", "192.0.2.21")
        files = {Path(item["path"]).name: item for item in yaml.safe_load(self.data.read_text())["write_files"]}
        self.assertEqual(base64.b64decode(files["ablecube-agent.rpm"]["content"]), b"new-agent-package")
        self.assertEqual(base64.b64decode(files["node.key"]["content"]), b"unique-scvm1-node.key")

    def test_real_scvm_template_never_seeds_world_writable_cluster_json(self):
        tree = ast.parse((REPO / "tools/cloudinit/gencloudinit.py").read_text())
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "scvmGen")
        namespace = {"json": json, "yaml": yaml, "base64": base64, "tmpdir": str(self.root),
                     "pluginpath": str(REPO), "os_type": "ablestack-hci", "createReturn": lambda **kwargs: json.dumps(kwargs)}
        (self.root / "network-config.mgmt").write_text(yaml.safe_dump({"network": {"version": 1, "config": []}}))
        exec(compile(ast.Module(body=[function], type_ignores=[]), "gencloudinit.py", "exec"), namespace)
        namespace["scvmGen"](pn_nic="eth1", pn_ip="198.51.100.11", cn_nic="eth2", cn_ip="203.0.113.11")
        entries = [item for item in yaml.safe_load(self.data.read_text())["write_files"]
                   if item["path"].endswith("/tools/properties/cluster.json")]
        self.assertTrue(entries)
        self.assertTrue(all(item["permissions"] == "0600" for item in entries))

    def role_seed(self, vm, cluster_type="ablestack-hci", storage_bonds=None, storage_passthrough=False):
        (self.root / "network-config.mgmt").write_text(yaml.safe_dump({"network": {"version": 1, "config": [
            {"type": "physical", "name": "enp0s20", "subnets": [{"type": "static", "address": "192.0.2.21/24"}]}
        ]}}))
        tree = ast.parse((REPO / "tools/cloudinit/gencloudinit.py").read_text())
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and
                     node.name in ("genMeta", "genUserFromFile", "normalize_pubkey", vm + "Gen")]
        namespace = {"json": json, "yaml": yaml, "base64": base64, "tmpdir": str(self.root),
                     "pluginpath": str(REPO), "os_type": cluster_type, "createReturn": lambda **kwargs: json.dumps(kwargs),
                     "bond_profiles": bond_profiles, "normalize_storage_bonds": normalize_storage_bonds,
                     "passthrough_profile": passthrough_profile, "pci_naming_rules": pci_naming_rules}
        exec(compile(ast.Module(body=functions, type_ignores=[]), "gencloudinit.py", "exec"), namespace)
        files = [self.root / filename for filename in ("public-key", "private-key", "hosts")]
        for path in files:
            path.write_text("fixture")
        namespace["genUserFromFile"](*files, vm)
        data = yaml.safe_load(self.data.read_text())
        data["runcmd"] = [["existing-bootstrap"]]
        self.data.write_text(yaml.safe_dump(data))
        if vm == "scvm":
            namespace["scvmGen"](pn_nic="enp0s21", pn_ip="198.51.100.11", cn_nic="enp0s22", cn_ip="203.0.113.11",
                                 storage_bonds=storage_bonds, storage_passthrough=storage_passthrough)
            hostname, address, bundle = "scvm1", "192.0.2.21", self.bundle
        else:
            deployment_id = "7275a4d8-f200-11f1-af7c-0024816b756c"
            namespace["genMeta"]("ccvm", instance_id=deployment_id)
            namespace["ccvmGen"](sn_nic=None, sn_ip=None, sn_prefix=None, sn_gw=None, sn_dns=None,
                                 deployment_id=deployment_id)
            hostname, address, bundle = "ccvm", "192.0.2.31", self.root / "ccvm"
            bundle.mkdir()
            (bundle / "agent.json").write_text(json.dumps({"enabled": True, "node_id": hostname, "listen": address}))
            for name in ("ca.crt", "node.crt", "node.key", "ablecube-agent.rpm"):
                (bundle / name).write_bytes(("unique-ccvm-" + name).encode())
        with patch.object(config, "load_config", return_value={"bootstrap_bundles": {hostname: str(bundle)}}):
            self.attach(hostname, address, "enp0s20")
        return yaml.safe_load(self.data.read_text())

    def test_bridged_scvm_enables_cockpit_without_seeding_a_nic_rename(self):
        for cluster_type in ("ablestack-hci", "ablestack-hci-filesystem", "powerflex"):
            with self.subTest(cluster_type=cluster_type):
                seed = self.role_seed("scvm", cluster_type)
                enrollment = "/var/lib/ablestack/cube-agent/enrollment/scvm1"
                self.assertEqual(seed["runcmd"], [
                    "set -eu",
                    ["/bin/sh", enrollment + "/bootstrap-vm.sh", enrollment],
                    ["/usr/bin/systemctl", "enable", "--now", "cockpit.socket"],
                    ["/bin/bash", "/usr/local/sbin/ablestack-vm-root-ssh"],
                    ["/usr/bin/passwd", "--expire", "ablestack"],
                ])
                users = {user["name"]: user for user in seed["users"]}
                self.assertNotIn("ablecloud", users)
                operator = users["ablestack"]
                self.assertEqual(operator["gecos"], "ablestack")
                self.assertTrue(operator["hashed_passwd"].startswith("$6$"))
                self.assert_root_key_policy(seed, users["root"])
                self.assertEqual(operator["sudo"], "ALL=(ALL) NOPASSWD:ALL")
                self.assertEqual(operator["ssh_authorized_keys"], ["fixture"])
                if cluster_type.startswith("ablestack-hci"):
                    cephadm = users["ablestack-cephadm"]
                    self.assertTrue(cephadm["lock_passwd"])
                    self.assertEqual(cephadm["ssh_authorized_keys"], ["fixture"])
                    self.assertEqual(cephadm["sudo"], "ALL=(ALL) NOPASSWD:ALL")
                    self.assertNotIn("hashed_passwd", cephadm)
                    self.assertNotIn("plain_text_passwd", cephadm)
                else:
                    self.assertNotIn("ablestack-cephadm", users)
                operator_keys = [file for file in seed["write_files"]
                                 if file["path"].startswith("/home/ablestack/.ssh/")]
                self.assertEqual(len(operator_keys), 2)
                self.assertTrue(all(file["owner"] == "ablestack:ablestack" and file["defer"]
                                    for file in operator_keys))
                self.assertNotIn("sortEth.sh", yaml.safe_dump(seed))
                self.assertNotIn("power_state", seed)
                network = yaml.safe_load((self.root / "network-config").read_text())["network"]["config"]
                self.assertEqual([nic["name"] for nic in network], ["enp0s20", "enp0s21", "enp0s22"])
                self.assertEqual([nic["mtu"] for nic in network[1:]], [9000, 9000])

    def test_scvm_single_passthrough_applies_static_profiles_by_guest_pci_path(self):
        seed = self.role_seed("scvm", storage_passthrough=True)
        network = yaml.safe_load((self.root / "network-config").read_text())["network"]["config"]
        self.assertEqual([nic["name"] for nic in network], ["enp0s20"])
        self.assertNotIn("power_state", seed)
        self.assertFalse(any("udev/rules.d" in file["path"] for file in seed["write_files"]))
        profiles = {Path(file["path"]).stem: file for file in seed["write_files"] if file["path"].endswith(".nmconnection")}
        self.assertEqual(set(profiles), {"ablestack-storage-pn", "ablestack-storage-cn"})
        self.assertIn(["/usr/bin/nmcli", "connection", "load", *[file["path"] for file in profiles.values()]], seed["runcmd"])
        for role, path, ip in (("pn", "pci-0000:00:15.0;", "198.51.100.11/24"),
                               ("cn", "pci-0000:00:16.0;", "203.0.113.11/24")):
            name = f"ablestack-storage-{role}"
            self.assertEqual(profiles[name]["permissions"], "0600")
            profile = ConfigParser()
            profile.read_string(base64.b64decode(profiles[name]["content"]).decode())
            self.assertEqual(profile["connection"]["id"], name)
            self.assertNotIn("interface-name", profile["connection"])
            self.assertTrue(profile["connection"].getboolean("autoconnect"))
            self.assertEqual(profile["match"]["path"], path)
            self.assertEqual(profile["ethernet"].getint("mtu"), 9000)
            self.assertEqual(profile["ipv4"]["address1"], ip)
            self.assertEqual(profile["ipv4"]["method"], "manual")
            self.assertTrue(profile["ipv4"].getboolean("never-default"))
            self.assertIn(["/usr/bin/nmcli", "--wait", "0", "connection", "up", "id", name], seed["runcmd"])

    def test_ccvm_enrolls_agent_but_disables_cockpit_and_stops_its_web_service(self):
        seed = self.role_seed("ccvm")
        metadata = yaml.safe_load((self.root / "meta-data").read_text())
        identity = next(item for item in seed["write_files"] if item["path"] == "/etc/ablestack/ccvm-deployment-id")
        self.assertEqual(identity["content"].strip(), metadata["instance-id"])
        self.assertEqual(metadata["local-hostname"], "ccvm")
        commands = seed["runcmd"]
        self.assertEqual(commands[1], ["/bin/sh", "/var/lib/ablestack/cube-agent/enrollment/ccvm/bootstrap-vm.sh",
                                       "/var/lib/ablestack/cube-agent/enrollment/ccvm"])
        self.assertIn(["/usr/bin/systemctl", "disable", "--now", "cockpit.socket"], commands)
        self.assertIn(["/usr/bin/systemctl", "stop", "cockpit.service"], commands)
        self.assertFalse(any(isinstance(command, list) and "enable" in command and
                             any(str(part).startswith("cockpit.") for part in command)
                             for command in seed.get("bootcmd", []) + commands))
        self.assertEqual(commands[-3:], [
            ["existing-bootstrap"],
            ["/bin/bash", "/usr/local/sbin/ablestack-vm-root-ssh"],
            ["/usr/bin/passwd", "--expire", "ablestack"],
        ])
        users = {user["name"]: user for user in seed["users"]}
        self.assertNotIn("ablecloud", users)
        self.assertNotIn("ablestack-cephadm", users)
        operator = users["ablestack"]
        self.assertEqual(operator["gecos"], "ablestack")
        self.assertTrue(operator["hashed_passwd"].startswith("$6$"))
        self.assert_root_key_policy(seed, users["root"])
        self.assertEqual(operator["sudo"], "ALL=(ALL) NOPASSWD:ALL")

    def assert_root_key_policy(self, seed, root):
        self.assertEqual(root, {"name": "root", "lock_passwd": True, "ssh_authorized_keys": ["fixture"]})
        self.assertTrue(seed["ssh_deletekeys"])
        script = next(file for file in seed["write_files"] if file["path"] == "/usr/local/sbin/ablestack-vm-root-ssh")
        self.assertEqual(script["permissions"], "0700")
        self.assertEqual(base64.b64decode(script["content"]), (REPO / "shell/host/vm-root-ssh.sh").read_bytes())

    def test_scvm_seed_applies_each_mtu_to_its_bond_and_member_interfaces(self):
        seed = self.role_seed("scvm", storage_bonds={
            "pn": {"name": "bond0", "primary": "enp0s23", "updelay_ms": 200, "mac": "02:10:22:00:00:01"},
            "cn": {"name": "bond1", "mode": "balance-xor", "monitoring": "arp", "interval_ms": 300,
                   "arp_targets": ["203.0.113.12", "203.0.113.13"], "mtu": 1500},
        })
        network = yaml.safe_load((self.root / "network-config").read_text())["network"]["config"]
        self.assertEqual([nic["name"] for nic in network], ["enp0s20"])
        self.assertNotIn("mtu", network[0])
        configs = {}
        controller_paths = {}
        for file in seed["write_files"]:
            if file["path"].endswith(".nmconnection"):
                self.assertTrue(file["path"].startswith("/etc/NetworkManager/system-connections/"))
                self.assertEqual(file["permissions"], "0600")
                self.assertEqual(file["encoding"], "b64")
                profile = ConfigParser()
                profile.read_string(base64.b64decode(file["content"]).decode())
                self.assertTrue(profile["connection"].getboolean("autoconnect"))
                name = profile["connection"]["interface-name"]
                configs[name] = profile
                if profile["connection"]["type"] == "bond":
                    controller_paths[name] = Path(file["path"]).name
        self.assertEqual(len(configs), 6)
        for role, name, ip, mtu in (("pn", "bond0", "198.51.100.11/24", 9000), ("cn", "bond1", "203.0.113.11/24", 1500)):
            self.assertEqual(controller_paths[name], f"ablestack-storage-{role}.nmconnection")
            self.assertEqual(configs[name]["connection"]["type"], "bond")
            self.assertEqual(configs[name]["ethernet"].getint("mtu"), mtu)
            self.assertEqual(configs[name]["connection"].getint("autoconnect-slaves"), 1)
            self.assertEqual(configs[name]["ipv4"]["method"], "manual")
            self.assertEqual(configs[name]["ipv4"]["address1"], ip)
            for port in GUEST_NICS[role]:
                self.assertEqual(configs[port]["ethernet"].getint("mtu"), mtu)
                self.assertEqual(configs[port]["connection"]["master"], name)
                self.assertEqual(configs[port]["connection"]["slave-type"], "bond")
                self.assertNotIn("ipv4", configs[port])
                self.assertNotIn("ipv6", configs[port])
        self.assertEqual(configs["bond0"]["ethernet"]["cloned-mac-address"], "02:10:22:00:00:01")
        self.assertEqual(dict(configs["bond0"]["bond"]), {"mode": "active-backup", "primary": "enp0s23",
                                                           "miimon": "100", "updelay": "200", "downdelay": "0"})
        self.assertEqual(dict(configs["bond1"]["bond"]), {"mode": "balance-xor", "miimon": "0",
                                                           "arp_interval": "300", "arp_ip_target": "203.0.113.12,203.0.113.13"})
        rules = next(file for file in seed["write_files"] if file["path"].endswith("71-ablestack-scvm-nics.rules"))
        names = base64.b64decode(rules["content"]).decode()
        self.assertEqual(len(names.splitlines()), 5)
        self.assertIn('KERNELS=="0000:00:17.0", ATTR{type}=="1", NAME="enp0s23"', names)
        self.assertNotIn('ATTR{address}', names)
        self.assertEqual(seed["power_state"], {"mode": "reboot"})
        self.assertIn(["/usr/bin/systemctl", "enable", "--now", "cockpit.socket"], seed["runcmd"])
        self.assertEqual(seed["runcmd"][-1], ["/usr/bin/passwd", "--expire", "ablestack"])
        self.assertNotIn("sortEth.sh", yaml.safe_dump(seed))

    def test_scvm_802_3ad_profile_keeps_the_configured_lacp_rate(self):
        settings = normalize_storage_bonds({"pn": {"mode": "802.3ad", "lacp_rate": "fast"}})
        _, profile = next(bond_profiles("pn", settings["pn"], "198.51.100.11/24"))
        config = ConfigParser()
        config.read_string(profile)
        self.assertEqual(config["bond"]["mode"], "802.3ad")
        self.assertEqual(config["bond"]["lacp_rate"], "fast")

    def test_real_certificates_and_seeded_profile_complete_scvm_and_ccvm_registration(self):
        env = dict(os.environ)
        openssl_dir = Path("/opt/homebrew/opt/openssl@1.1/bin")
        if platform.system() == "Darwin" and openssl_dir.is_dir():
            env["PATH"] = str(openssl_dir) + ":" + env.get("PATH", "")
        inventory = self.root / "inventory.json"
        inventory.write_text(json.dumps(cluster_enrollment.cluster_layout(self.profile)["inventory"]))
        umask = os.umask(0o077)
        try:
            with patch.dict(os.environ, env, clear=True):
                provision.init_ca(self.root / "ca")
                provision.issue_bundles(self.root / "ca", inventory, self.root / "real-bundles")
                for name, address in (("scvm1", "192.0.2.21"), ("ccvm", "192.0.2.31")):
                    bundle = self.root / "real-bundles" / name
                    (bundle / "ablecube-agent.rpm").write_bytes(b"agent-rpm")
                    # Reproduce the reported legacy 0777 entry, then require the final
                    # seed to contain exactly one protected cluster profile.
                    self.data.write_text(yaml.safe_dump({"write_files": [{"path": str(node_setup.CLUSTER_JSON),
                                              "permissions": "0777", "content": "old"}]}))
                    with patch.object(config, "load_config", return_value={"bootstrap_bundles": {name: str(bundle)}}):
                        self.attach(name, address, "enp0s20")
                    data = yaml.safe_load(self.data.read_text())
                    self.assertEqual(sum(item["path"] == str(node_setup.CLUSTER_JSON) for item in data["write_files"]), 1)
                    guest = self.root / ("guest-" + name)
                    for item in data["write_files"]:
                        path = guest / item["path"].lstrip("/")
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(base64.b64decode(item["content"]))
                        path.chmod(int(item["permissions"], 8))
                    profile_path = guest / str(node_setup.CLUSTER_JSON).lstrip("/")
                    profile = node_setup.read_json(profile_path)
                    stage = guest / "var/lib/ablestack/cube-agent/enrollment" / name
                    result = node_setup.initialize(node_setup.read_json(stage / "install.json"), bundle=stage,
                         config_dir=guest / "etc/ablestack/node-agent", state_dir=guest / "var/lib/ablestack/cube-agent",
                         addresses=[{"interface": "renamed-mgmt", "address": address}], hostname=name, cluster=profile)
                    self.assertEqual(result["status"], "ready")
                    settings = node_setup.read_json(guest / "etc/ablestack/node-agent/agent.json")
                    self.assertTrue(settings["enabled"])
                    self.assertEqual(settings["node_id"], name)
                    for filename in ("ca.crt", "node.crt", "node.key"):
                        self.assertTrue((guest / "etc/ablestack/node-agent" / filename).is_file())
                    registration_path = profile_path.with_name(name + ".cube-agent.json")
                    self.assertEqual(stat.S_IMODE(registration_path.stat().st_mode), 0o600)
                    self.assertEqual(set(node_setup.read_json(registration_path)["bundles"]), {name})
        finally:
            os.umask(umask)


class VmBootstrapCommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cube-vm-firstboot-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        (self.bundle / "install.json").write_text('{"mode":"member"}')
        (self.bundle / "ablecube-agent.rpm").write_bytes(b"fixture")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "commands.log"
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ.get("PATH", ""), TEST_LOG=str(self.log))
        self.stub("aspkg", 'printf "package\\n" >> "$TEST_LOG"\nexit "${TEST_PACKAGE_EXIT:-0}"\n')
        self.stub("systemctl", 'printf "systemctl %s\\n" "$*" >> "$TEST_LOG"\n')
        setup = self.stub("node-setup", 'printf "node-setup %s\\n" "$*" >> "$TEST_LOG"\nexit "${TEST_SETUP_EXIT:-0}"\n')
        source = (REPO / "tools/node-agent/bootstrap-vm.sh").read_text()
        source = source.replace("config_dir=/etc/ablestack/node-agent", "config_dir=" + shlex.quote(str(self.root / "config")))
        source = source.replace("/usr/libexec/ablestack/node-setup", shlex.quote(str(setup)))
        self.script = self.root / "bootstrap-vm.sh"
        self.script.write_text(source)

    def stub(self, name, text):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + text)
        path.chmod(0o755)
        return path

    def run_bootstrap(self):
        return subprocess.run(["/bin/sh", str(self.script), str(self.bundle)], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)

    def test_installs_policy_and_enables_retry_units_before_enrolling(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        calls = self.log.read_text()
        self.assertIn("enable cube-agent-setup.service cube-agent-setup.path cube-agent.service", calls)
        self.assertIn("--restart", calls)
        self.assertIn("is-active --quiet cube-agent.service", calls)
        self.assertEqual(stat.S_IMODE((self.root / "config/install.json").stat().st_mode), 0o600)

    def test_package_failure_cannot_be_hidden_by_later_successful_commands(self):
        self.env["TEST_PACKAGE_EXIT"] = "7"
        self.assertEqual(self.run_bootstrap().returncode, 7)
        self.assertEqual(self.log.read_text(), "package\n")

    def test_certificate_failure_is_not_reported_as_success(self):
        self.env["TEST_SETUP_EXIT"] = "1"
        self.assertEqual(self.run_bootstrap().returncode, 1)
        self.assertNotIn("is-active", self.log.read_text())

    def test_pending_network_preserves_policy_and_queues_setup(self):
        self.env["TEST_SETUP_EXIT"] = "75"
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.assertIn("systemctl --no-block start cube-agent-setup.service", self.log.read_text())
        self.assertNotIn("is-active", self.log.read_text())

if __name__ == "__main__":
    unittest.main()
