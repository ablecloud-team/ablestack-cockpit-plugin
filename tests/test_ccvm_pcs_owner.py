"""Deployment completion must find the one CCVM on any PCS candidate."""
import ast
import ipaddress
import json
from pathlib import Path
import socket
import subprocess
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]


class CcvmOwnerTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((REPO / "python/vm/setup_pcs_cluster.py").read_text())
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "ccvmIsRunning")
        namespace = {"json": json, "subprocess": subprocess}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "setup_pcs_cluster.py", "exec"), namespace)
        self.running = namespace["ccvmIsRunning"]

    def test_ccvm_on_third_host_completes_deployment(self):
        with patch.object(subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0, "shut off\n"),
                          subprocess.CompletedProcess([], 1, ""), subprocess.CompletedProcess([], 0, "running\n")]) as run:
            self.assertTrue(self.running(["cube1", "cube2", "cube3"]))
        self.assertEqual([call.args[0][call.args[0].index("--target") + 1] for call in run.call_args_list],
                         ["cube1", "cube2", "cube3"])
        for call in run.call_args_list:
            self.assertEqual(call.args[0][0], "/usr/libexec/ablestack/node-remote")
            self.assertEqual(json.loads(call.args[0][call.args[0].index("--argv-json") + 1]),
                             ["virsh", "-c", "qemu:///system", "domstate", "ccvm"])

    def test_unreachable_host_does_not_hide_ccvm_on_another_candidate(self):
        with patch.object(subprocess, "run", side_effect=[subprocess.TimeoutExpired([], 8),
                          subprocess.CompletedProcess([], 0, "running\n")]):
            self.assertTrue(self.running(["cube1", "cube2"]))

    def test_no_running_ccvm_is_not_reported_as_success(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "shut off\n")):
            self.assertFalse(self.running(["cube1", "cube2", "cube3"]))


class StoragePcsStatusTests(unittest.TestCase):
    def test_without_ccvm_storage_status_uses_real_members_and_fencing(self):
        script = REPO / "python/cloud_cluster_status/card-cloud-cluster-status.py"
        tree = ast.parse(script.read_text())
        functions = {"xml_flag", "node_display", "fencing_detail", "infrastructureDetail"}
        namespace = {"json": json, "ET": ET, "ipaddress": ipaddress, "socket": socket, "subprocess": subprocess,
                     "read_host_profile": dict, "service_states": dict,
                     "createReturn": lambda **result: result}
        exec(compile(ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef)
                                      and node.name in functions], type_ignores=[]), str(script), "exec"), namespace)
        xml = """<crm_mon><summary><stack type="corosync" pacemakerd-state="running"/>
            <current_dc name="cube1"/><cluster_options stonith-enabled="true"/></summary>
            <nodes><node name="cube1" online="true"/><node name="cube2" online="true"/></nodes>
            <resources><resource id="fence-cube1" resource_agent="stonith:fence_ipmilan" role="Started">
            <node name="cube2"/></resource></resources></crm_mon>"""
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, xml)):
            local = namespace["infrastructureDetail"]()["val"]
            storage = namespace["infrastructureDetail"](storage_only=True)["val"]
        self.assertEqual(local["health"], "warn")
        self.assertEqual(storage["health"], "ok")
        self.assertEqual(storage["online_nodes"], ["cube1", "cube2"])
        self.assertEqual(storage["fencing"]["devices"][0]["running_nodes"], ["cube2"])


if __name__ == "__main__":
    unittest.main()
