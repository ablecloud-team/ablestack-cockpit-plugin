"""Render real VM templates without libvirt, host firewall or remote execution."""
import ast
from contextlib import nullcontext, redirect_stdout
import fileinput
from functools import partial
import importlib.util
import io
import json
from pathlib import Path
import random
import shlex
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "python/vm"))
from scvm_bonding import GUEST_SLOTS

SPEC = importlib.util.spec_from_file_location("scvm_numa", REPO / "python/vm/scvm_numa.py")
numa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(numa)


class VmBridgeXmlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cube-vm-bridge-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "tools/xml-template").mkdir(parents=True)
        for name in ("ccvm", "scvm"):
            (self.root / "tools/vmconfig" / name).mkdir(parents=True)
            shutil.copyfile(REPO / "tools/xml-template" / (name + "-xml-template.xml"),
                            self.root / "tools/xml-template" / (name + "-xml-template.xml"))
        shutil.copyfile(REPO / "tools/xml-template/powerflex-scvm-xml-template.xml",
                        self.root / "tools/xml-template/powerflex-scvm-xml-template.xml")
        self.ovs = False
        self.commands = []
        self.sysfs = self.root / 'sys/class/block'
        self.host_sysfs = self.root / 'sys'

    def sysfs_value(self, relative, value):
        path = self.host_sysfs / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(value) + "\n")

    def pci(self, address, node):
        relative = f"devices/pci{address[:-5]}/{address}"
        self.sysfs_value(f"{relative}/numa_node", node)
        link = self.host_sysfs / "bus/pci/devices" / address
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(self.host_sysfs / relative)
        return link.resolve()

    def attached_disk(self, name, parent, rotational, alias_type):
        block = parent / name
        block.mkdir(parents=True, exist_ok=True)
        self.sysfs.mkdir(parents=True, exist_ok=True)
        (self.sysfs / name).symlink_to(block)
        return self.disk(name, rotational, alias_type)

    def disk(self, name, rotational, alias_type='by-id'):
        device = self.root / 'dev' / name
        device.parent.mkdir(parents=True, exist_ok=True)
        device.touch()
        if rotational is not None:
            queue = self.sysfs / name / 'queue'
            queue.mkdir(parents=True, exist_ok=True)
            (queue / 'rotational').write_text(rotational)
        alias = self.root / 'dev/disk' / alias_type / ('fixture-' + name)
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.symlink_to(device)
        return str(alias)

    def system(self, command):
        self.commands.append(command)
        if command.startswith("systemctl is-active openvswitch"):
            return 0 if self.ovs else 3
        if command.startswith("yes|cp -f "):
            source, destination = shlex.split(command[len("yes|cp -f "):])
            shutil.copyfile(source, destination)
        elif command.startswith("/usr/bin/cp -f "):
            source, destination = shlex.split(command[len("/usr/bin/cp -f "):])
            shutil.copyfile(source, destination)
        elif command.startswith("mv "):
            source, destination = shlex.split(command[len("mv "):])
            shutil.move(source, destination)
        # All remaining commands (including remote copy, chmod and cleanup) are
        # recorded only. These tests never invoke a host command or another node.
        return 0

    def render(self, name, cluster_type="ablestack-hci", **changes):
        tree = ast.parse((REPO / "python/vm" / ("create_" + name + "_xml.py")).read_text())
        create = "createCcvmXml" if name == "ccvm" else "createScvmXml"
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in (create, "generateMacAddress", "generateDecToHex", "isNonRotationalDisk")]
        namespace = {"os": SimpleNamespace(system=self.system), "fileinput": fileinput, "sys": sys,
                     "random": random, "uuid": uuid, "Path": Path, "pluginpath": str(self.root), "os_type": cluster_type,
                     "createReturn": lambda **kwargs: kwargs}
        exec(compile(ast.Module(body=functions, type_ignores=[]), name + "-xml.py", "exec"), namespace)
        if name == 'scvm':
            namespace['isNonRotationalDisk'] = partial(namespace['isNonRotationalDisk'], sysfs_root=self.sysfs)
            namespace['configure_storage_numa'] = partial(numa.configure_storage_numa, sysfs=self.host_sysfs)
            namespace['storage_pci_address'] = numa.storage_pci_address
        options = dict(cpu=8, memory=16, fresh=False, management_network_bridge="bridge0", service_network_bridge="bridge1",
                       host_names=["cube1 cube2 cube3"], storage_traffic_network_type="bridge",
                       server_network_bridge="storage0", replication_network_bridge="replication0",
                       disk_type="lun_passthrough", lun_passthrough_list=["/dev/fixture-lun"],
                       server_nic_passthrough="0000:41:00.0", replication_nic_passthrough="0000:42:00.0")
        options.update(changes)
        result = namespace[create](SimpleNamespace(**options))
        self.assertEqual(result["code"], 200, result)
        self.result = result["val"]
        filename = "ccvm-temp.xml" if name == "ccvm" else "scvm.xml"
        return ET.parse(self.root / "tools/vmconfig" / name / filename).getroot()

    def test_fresh_scvm_xml_uses_only_the_system_disk_and_new_firmware_state(self):
        first = self.render("scvm", disk_type="none")
        second = self.render("scvm", disk_type="none")
        self.assertEqual([disk.find("source").get("file") for disk in first.findall("devices/disk[@device='disk']")],
                         ["/var/lib/libvirt/images/scvm.qcow2"])
        self.assertFalse(first.findall("devices/disk[@device='lun']"))
        self.assertFalse(first.findall("devices/hostdev"))
        self.assertTrue(first.findtext("os/nvram").startswith("/var/lib/libvirt/qemu/nvram/scvm-"))
        self.assertNotEqual(first.findtext("os/nvram"), second.findtext("os/nvram"))

    def test_scvm_bonding_pci_mapping_matches_the_nocloud_member_names(self):
        for kind in ('ablestack-hci', 'powerflex'):
            with self.subTest(kind=kind):
                domain = self.render('scvm', cluster_type=kind, disk_type='none',
                                     storage_traffic_network_type='nic_passthrough_bonding',
                                     server_nic_passthrough_bonding_list=['0000:41:00.0', '0000:42:00.0'],
                                     replication_nic_passthrough_bonding_list=['0000:41:00.1', '0000:42:00.1'])
                slots = {}
                for nic in domain.findall('devices/hostdev'):
                    source = nic.find('source/address')
                    bus, port = int(source.get('bus'), 16), int(source.get('function'), 16)
                    slots[bus, port] = int(nic.find('address').get('slot'), 16)
                self.assertEqual(slots, {(0x41, 0): GUEST_SLOTS['pn'][0], (0x42, 0): GUEST_SLOTS['pn'][1],
                                         (0x41, 1): GUEST_SLOTS['cn'][0], (0x42, 1): GUEST_SLOTS['cn'][1]})

    def test_scvm_lifecycle_preserves_the_saved_definition_and_returns_a_distinct_missing_backup_result(self):
        tree = ast.parse((REPO / "python/scvm_status/scvm_status_update.py").read_text())
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in
                     ("scvm_is_defined", "deleteStorageVM", "restoreStorageVM", "require_stopped_scvm")]
        definition = "<domain><name>scvm</name></domain>"
        saved_xml = self.root / "tools/vmconfig/scvm/scvm.xml"
        virsh = Mock(side_effect=["scvm\n", "shut off\n", definition, "", ""])
        saved_scvm_xml = Mock(return_value=None)
        namespace = {"Path": Path, "pluginpath": str(self.root), "tempfile": tempfile, "json": json,
                     "createReturn": lambda **value: json.dumps(value), "virsh": virsh,
                     "saved_scvm_xml": saved_scvm_xml, "parse_domain": numa.parse_domain,
                     "reserve_scvm_hugepages": lambda _domain: nullcontext(), "ParseError": ET.ParseError}
        exec(compile(ast.Module(body=functions, type_ignores=[]), "scvm_status_update.py", "exec"), namespace)

        def execute(action):
            output = io.StringIO()
            with redirect_stdout(output):
                namespace[action]()
            return json.loads(output.getvalue())

        self.assertEqual(execute("deleteStorageVM")["code"], 200)
        self.assertEqual(saved_xml.read_text(), definition)
        virsh.assert_any_call("undefine", "scvm", "--keep-nvram")

        virsh.reset_mock(side_effect=True)
        virsh.return_value = ""
        self.assertEqual(execute("deleteStorageVM")["code"], 500)
        virsh.assert_called_once_with("list", "--all", "--name")

        virsh.reset_mock()
        self.assertEqual(execute("restoreStorageVM")["val"], {"restore_available": False})
        virsh.assert_called_once_with("list", "--all", "--name")

        saved_scvm_xml.return_value = saved_xml
        self.assertTrue(execute("restoreStorageVM")["val"])
        virsh.assert_any_call("define", "--validate", str(saved_xml))
        virsh.assert_any_call("start", "scvm")

    def test_ccvm_linux_bridges_do_not_require_pass_through_filter_chains(self):
        root = self.render("ccvm")
        interfaces = root.findall("./devices/interface")
        self.assertEqual([interface.find("source").get("bridge") for interface in interfaces], ["bridge0", "bridge1"])
        self.assertFalse(root.findall(".//filterref"))
        self.assertEqual(root.find("./devices/disk[@device='cdrom']/source").get("file"),
                         "/var/lib/libvirt/images/ccvm-cloudinit.iso")
        self.assertEqual(root.find("./devices/disk[@type='network']/source").get("name"), "rbd/ccvm")
        self.assertEqual(root.find("vcpu").text, "8")
        self.assertEqual(root.find("memory").text, "16")

    def test_scvm_management_storage_replication_bridges_and_lun_remain_valid(self):
        root = self.render("scvm")
        self.assertEqual([source.get("bridge") for source in root.findall("./devices/interface/source")],
                         ["bridge0", "storage0", "replication0"])
        self.assertEqual([address.get("slot") for address in root.findall("./devices/interface/address")],
                         ["0x14", "0x15", "0x16"])
        self.assertFalse(root.findall(".//filterref"))
        self.assertEqual(root.find("./devices/disk[@device='lun']/source").get("dev"), "/dev/fixture-lun")
        self.assertEqual(root.find("./devices/disk[@device='cdrom']/source").get("file"),
                         "/var/lib/libvirt/images/scvm-cloudinit.iso")

    def test_disk_passthrough_maps_each_disk_to_the_configured_scsi_iothread(self):
        paths = [self.disk('sdb', '0\n'), self.disk('sdc', '1\n', 'by-path'), self.disk('nvme0n1', '0\n', 'by-path')]
        for cluster_type in ("ablestack-hci", "powerflex"):
            with self.subTest(cluster_type=cluster_type):
                root = self.render("scvm", cluster_type=cluster_type,
                                   disk_type="disk_passthrough", disk_passthrough_list=paths)
                self.assertEqual([item.text for item in root.findall("iothreads")], ["1"])
                controller = root.find("./devices/controller[@type='scsi'][@index='0']")
                self.assertEqual(controller.get("model"), "virtio-scsi")
                self.assertEqual(controller.find("driver").attrib, {"iothread": "1"})
                disks = root.findall("./devices/disk[@type='block'][@device='disk']")
                self.assertEqual(len(disks), 3)
                for index, disk in enumerate(disks):
                    self.assertEqual(disk.find("driver").attrib, {"name": "qemu", "type": "raw", "cache": "none",
                                                                 "io": "io_uring", "discard": "unmap"})
                    self.assertEqual(disk.find("source").get("dev"), paths[index])
                    expected_target = {"dev": ["sda", "sdb", "sdc"][index], "bus": "scsi"}
                    if index != 1:
                        expected_target['rotation_rate'] = '1'
                    self.assertEqual(disk.find("target").attrib, expected_target)
                    self.assertEqual(disk.find("blockio").attrib,
                                     {"logical_block_size": "512", "physical_block_size": "4096"})
                    self.assertEqual(disk.find("address").get("controller"), "0")
                    self.assertEqual(disk.find("address").get("unit"), str(index))
                boot_disk = root.find("./devices/disk[@type='file'][@device='disk']")
                self.assertEqual(boot_disk.find("driver").attrib, {"name": "qemu", "type": "qcow2"})

    def test_unknown_disk_media_does_not_set_rotation_rate(self):
        paths = [self.disk('sdb', None), self.disk('sdc', 'unknown\n'), str(self.root / 'missing-disk')]
        for cluster_type in ('ablestack-hci', 'powerflex'):
            with self.subTest(cluster_type=cluster_type):
                root = self.render('scvm', cluster_type=cluster_type,
                                   disk_type='disk_passthrough', disk_passthrough_list=paths)
                disks = root.findall("./devices/disk[@type='block'][@device='disk']")
                self.assertEqual(len(disks), len(paths))
                self.assertTrue(all('rotation_rate' not in disk.find('target').attrib for disk in disks))

    def test_pci_and_lun_passthrough_do_not_add_disk_iothread_or_sector_overrides(self):
        for disk_type in ("lun_passthrough", "raid_passthrough"):
            with self.subTest(disk_type=disk_type):
                root = self.render("scvm", disk_type=disk_type, raid_passthrough_list=["43:00.0"])
                self.assertIsNone(root.find("iothreads"))
                self.assertIsNone(root.find("./devices/controller[@type='scsi']/driver"))
                self.assertFalse(root.findall("./devices/disk/blockio"))
                if disk_type == "lun_passthrough":
                    lun = root.find("./devices/disk[@type='block'][@device='lun']")
                    self.assertEqual(lun.find("driver").attrib, {"name": "qemu", "type": "raw"})
                    self.assertIsNone(lun.find("target").get("rotation_rate"))
                else:
                    self.assertEqual(len(root.findall("./devices/hostdev")), 1)

    def test_scvm_pci_passthrough_does_not_turn_into_bridge_interfaces(self):
        root = self.render("scvm", storage_traffic_network_type="nic_passthrough")
        self.assertEqual(len(root.findall("./devices/interface")), 1)
        self.assertEqual(root.find("./devices/interface/address").get("slot"), "0x14")
        self.assertEqual([address.get("bus") for address in root.findall("./devices/hostdev/source/address")],
                         ["0x41", "0x42"])
        self.assertEqual([address.get("slot") for address in root.findall("./devices/hostdev/address")],
                         ["0x15", "0x16"])
        self.assertFalse(root.findall(".//filterref"))

    def test_raid_pins_all_32_vcpus_to_the_storage_controller_node(self):
        self.pci('0000:43:00.0', 0)
        self.pci('0000:41:00.0', 1)
        self.pci('0000:42:00.0', 1)
        self.sysfs_value("devices/system/cpu/online", "0-63")
        self.sysfs_value("devices/system/node/node0/cpulist", "0-15,32-47")
        root = self.render("scvm", cpu=32, fresh=True, disk_type="raid_passthrough",
                           raid_passthrough_list=["43:00.0"], storage_traffic_network_type="nic_passthrough")
        self.assertTrue(root.findtext("os/nvram").startswith("/var/lib/libvirt/qemu/nvram/scvm-"))
        self.assertEqual(root.find('vcpu').attrib, {'placement': 'static'})
        self.assertEqual([pin.attrib for pin in root.findall("cputune/vcpupin")],
                         [{"vcpu": str(index), "cpuset": "0-15,32-47"} for index in range(32)])
        self.assertEqual(root.find("numatune/memory").attrib, {"mode": "strict", "nodeset": "0"})
        self.assertEqual(self.result, {"numa_nodes": "0", "numa_cpus": "0-15,32-47"})
        self.assertIsNone(root.find("cputune/iothreadpin"))
        self.assertIsNone(root.find("cputune/emulatorpin"))
        self.assertIsNone(root.find("cpu/numa"))

    def test_raid_keeps_nonzero_pci_domain_and_excludes_offline_cpus(self):
        self.pci('0001:43:00.0', 2)
        self.sysfs_value("devices/system/cpu/online", "4-6,12-15")
        self.sysfs_value("devices/system/node/node2/cpulist", "4-7,12-15")
        root = self.render("scvm", disk_type="raid_passthrough", raid_passthrough_list=["0001:43:00.0"])
        self.assertEqual(root.find("devices/hostdev/source/address").get("domain"), "0x0001")
        self.assertEqual(root.find("cputune/vcpupin").get("cpuset"), "4-6,12-15")
        self.assertEqual(root.find("numatune/memory").get("nodeset"), "2")

    def test_disk_aliases_follow_each_physical_controller_and_pin_iothread(self):
        hba = self.pci('0000:43:00.0', 1)
        nvme = self.pci('0000:50:00.0', 3)
        disks = [
            self.attached_disk('sdb', hba / 'host1/target1:0:0/1:0:0:0/block', '1', 'by-id'),
            self.attached_disk('sdc', hba / 'host1/target1:0:1/1:0:1:0/block', '0', 'by-path'),
            self.attached_disk('nvme0n1', nvme / 'nvme/nvme0', '0', 'by-id'),
        ]
        self.sysfs_value("devices/system/cpu/online", "0-63")
        self.sysfs_value("devices/system/node/node1/cpulist", "8-11,24-27")
        self.sysfs_value("devices/system/node/node3/cpulist", "12-15,28-31")
        for cluster_type in ("ablestack-hci", "powerflex"):
            with self.subTest(cluster_type=cluster_type):
                root = self.render("scvm", cluster_type=cluster_type,
                                   disk_type="disk_passthrough", disk_passthrough_list=disks)
                pins = root.findall("cputune/vcpupin")
                self.assertEqual(len(pins), 8)
                self.assertTrue(all(pin.get("cpuset") == "8-15,24-31" for pin in pins))
                self.assertEqual(root.find("cputune/iothreadpin").attrib, {"iothread": "1", "cpuset": "8-15,24-31"})
                self.assertEqual(root.find("numatune/memory").attrib, {"mode": "strict", "nodeset": "1,3"})
                self.assertIsNotNone(root.find("memoryBacking/hugepages"))

    def test_unknown_device_numa_is_reported_without_guessing_node_zero(self):
        self.pci('0000:43:00.0', 0)
        self.pci('0000:44:00.0', -1)
        root = self.render("scvm", disk_type="raid_passthrough", raid_passthrough_list=["43:00.0", "44:00.0"])
        self.assertIsNone(root.find("cputune"))
        self.assertIsNone(root.find("numatune"))
        self.assertIn("44:00.0", self.result["numa_warning"])

    def test_resize_rebuilds_pins_and_memory_using_current_storage_pci_location(self):
        hba = self.pci("0000:43:00.0", 0)
        nic = self.pci("0000:41:00.0", 1)
        (hba / "class").write_text("0x010400\n")
        (nic / "class").write_text("0x020000\n")
        self.sysfs_value("devices/system/cpu/online", "0-63")
        self.sysfs_value("devices/system/node/node0/cpulist", "0-15,32-47")
        self.sysfs_value("devices/system/node/node1/cpulist", "16-31,48-63")
        domain = self.render("scvm", disk_type="raid_passthrough", raid_passthrough_list=["43:00.0"])
        devices = domain.find("devices")
        ET.SubElement(ET.SubElement(ET.SubElement(devices, "hostdev", type="pci"), "source"), "address",
                      domain="0x0000", bus="0x41", slot="0x00", function="0x0")
        ET.SubElement(domain.find("cputune"), "emulatorpin", cpuset="31")
        (hba / "numa_node").write_text("1\n")
        for cpu, memory in ((32, 32), (8, 16)):
            with self.subTest(cpu=cpu):
                result = numa.resize_scvm_domain(domain, cpu, memory, self.host_sysfs)
                self.assertEqual(result, {"numa_nodes": "1", "numa_cpus": "16-31,48-63"})
                self.assertEqual(domain.findtext("vcpu"), str(cpu))
                self.assertEqual(domain.findtext("memory"), str(memory))
                self.assertEqual(domain.findtext("currentMemory"), str(memory))
                self.assertEqual([pin.attrib for pin in domain.findall("cputune/vcpupin")],
                                 [{"vcpu": str(index), "cpuset": "16-31,48-63"} for index in range(cpu)])
                self.assertEqual(domain.find("numatune/memory").attrib, {"mode": "strict", "nodeset": "1"})
                self.assertEqual(domain.find("cputune/emulatorpin").get("cpuset"), "31")
                self.assertEqual(len(domain.findall("devices/hostdev")), 2)

    def test_resize_updates_existing_disk_iothread_and_honors_a_cpu_only_change(self):
        disk = self.attached_disk("sdb", self.pci("0000:43:00.0", 1), "0", "by-id")
        self.sysfs_value("devices/system/cpu/online", "0-15")
        self.sysfs_value("devices/system/node/node1/cpulist", "8-15")
        domain = self.render("scvm", disk_type="disk_passthrough", disk_passthrough_list=[disk])
        self.sysfs_value("devices/system/cpu/online", "0-14")
        numa.resize_scvm_domain(domain, 16, 0, self.host_sysfs)
        self.assertEqual(domain.findtext("memory"), "16")
        self.assertEqual(len(domain.findall("cputune/vcpupin")), 16)
        self.assertEqual([pin.attrib for pin in domain.findall("cputune/iothreadpin")],
                         [{"iothread": "1", "cpuset": "8-14"}])
        self.assertEqual(domain.find("devices/disk[@type='block']/source").get("dev"), disk)

    def test_resize_reserves_only_the_numa_page_deficit_and_rolls_back_on_define_failure(self):
        domain = ET.fromstring("""
            <domain><memory unit="KiB">33554432</memory><memoryBacking><hugepages/></memoryBacking>
            <numatune><memory mode="strict" nodeset="2"/></numatune></domain>
        """)
        relative_pool = "devices/system/node/node2/hugepages/hugepages-2048kB"
        self.sysfs_value(f"{relative_pool}/free_hugepages", 8192)
        self.sysfs_value(f"{relative_pool}/nr_hugepages", 10000)
        meminfo = self.root / "meminfo"
        meminfo.write_text("HugePages_Free: 12000\nHugePages_Rsvd: 0\nHugepagesize: 2048 kB\n")
        original_write = Path.write_text
        writes = []

        def write_sysfs(path, content, *args, **kwargs):
            if path.name == "nr_hugepages":
                delta = int(content) - int(path.read_text())
                free = path.with_name("free_hugepages")
                original_write(free, str(int(free.read_text()) + delta))
                original_write(meminfo, f"HugePages_Free: {int(free.read_text()) + 3808}\n"
                               "HugePages_Rsvd: 0\nHugepagesize: 2048 kB\n")
                writes.append((path, int(content)))
            return original_write(path, content, *args, **kwargs)

        resize = partial(numa.reserve_scvm_hugepages, domain, self.host_sysfs, meminfo)
        pool = self.host_sysfs / relative_pool / "nr_hugepages"
        with patch.object(Path, "write_text", write_sysfs):
            with self.assertRaisesRegex(RuntimeError, "define failed"), resize() as pages:
                self.assertEqual(pages, {"hugepage_size_kib": 2048, "hugepages_required": 16384})
                raise RuntimeError("define failed")
            self.assertEqual(writes, [(pool, 18192), (pool, 10000)])
            with resize():
                self.assertEqual(int(pool.read_text()), 18192)
            with resize():
                self.assertEqual(int(pool.read_text()), 18192)
        self.assertEqual(writes, [(pool, 18192), (pool, 10000), (pool, 18192)])

    def test_resource_cli_uses_one_validated_definition_only_for_a_stopped_scvm(self):
        source = REPO / "python/scvm_status/scvm_status_update.py"
        tree = ast.parse(source.read_text())
        commands = []
        domain_xml = '<domain><name>scvm</name><memory unit="KiB">16777216</memory><vcpu>8</vcpu></domain>'
        state = "running"

        def virsh(*args):
            commands.append(args[0])
            if args[0] == "domstate":
                return state
            if args[0] == "dumpxml":
                self.assertEqual(args, ("dumpxml", "--inactive", "scvm"))
                return domain_xml
            self.assertEqual(args[:2], ("define", "--validate"))
            candidate = ET.parse(args[2]).getroot()
            self.assertEqual(candidate.findtext("vcpu"), "16")
            self.assertEqual(candidate.findtext("memory"), "32")
            return ""

        namespace = {
            "Path": Path, "ParseError": ET.ParseError, "json": json, "tempfile": tempfile,
            "virsh": virsh, "parse_domain": numa.parse_domain, "write_domain": numa.write_domain,
            "resize_scvm_domain": partial(numa.resize_scvm_domain, sysfs=self.host_sysfs),
            "reserve_scvm_hugepages": lambda _domain: nullcontext({"hugepages_required": 16384}),
            "createReturn": lambda **result: json.dumps(result),
        }
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name in ("require_stopped_scvm", "updateStorageVM")]
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
        with redirect_stdout(io.StringIO()) as output:
            namespace["updateStorageVM"](16, 32)
        self.assertEqual(json.loads(output.getvalue())["code"], 500)
        self.assertEqual(commands, ["domstate"])
        state = "shut off"
        commands.clear()
        with redirect_stdout(io.StringIO()) as output:
            namespace["updateStorageVM"](16, 32)
        self.assertEqual(json.loads(output.getvalue())["code"], 200)
        self.assertEqual(commands, ["domstate", "dumpxml", "domstate", "define"])

    def test_custom_numa_policy_in_template_is_preserved(self):
        template = self.root / "tools/xml-template/scvm-xml-template.xml"
        template.write_text(template.read_text().replace(
            "  <os>", '  <numatune><memory mode="preferred" nodeset="1"/></numatune>\n  <os>', 1))
        root = self.render("scvm", disk_type="raid_passthrough", raid_passthrough_list=["43:00.0"])
        self.assertEqual(root.find("numatune/memory").attrib, {"mode": "preferred", "nodeset": "1"})
        self.assertIsNone(root.find("cputune"))

    def test_strict_numa_requires_enough_default_hugepages_on_the_selected_node(self):
        self.pci('0000:43:00.0', 2)
        self.sysfs_value("devices/system/cpu/online", "0-15")
        self.sysfs_value("devices/system/node/node2/cpulist", "8-15")
        self.render("scvm", disk_type="raid_passthrough", raid_passthrough_list=["43:00.0"])
        xml_path = self.root / "tools/vmconfig/scvm/scvm.xml"
        meminfo = self.root / "meminfo"
        meminfo.write_text("HugePages_Free: 16384\nHugePages_Rsvd: 0\nHugepagesize: 2048 kB\n")
        free_pages = "devices/system/node/node2/hugepages/hugepages-2048kB/free_hugepages"
        self.sysfs_value(free_pages, 4096)
        with self.assertRaisesRegex(ValueError, "노드 2.*필요 8192개, 사용 가능 4096개"):
            numa.check_numa_hugepages(xml_path, self.host_sysfs, meminfo)

        # The normal deployment entry point must stop before copying or starting the VM.
        setup_tree = ast.parse((REPO / "python/vm/setup_storage_vm.py").read_text())
        setup_function = next(node for node in setup_tree.body
                              if isinstance(node, ast.FunctionDef) and node.name == "setupStorageVm")
        copy_image = Mock()
        domain_command = Mock()
        namespace = {
            "Path": Path,
            "ParseError": ET.ParseError,
            "pluginpath": str(self.root),
            "check_numa_hugepages": partial(numa.check_numa_hugepages, sysfs=self.host_sysfs, meminfo_path=meminfo),
            "copy_image": copy_image,
            "subprocess": domain_command,
            "createReturn": lambda **result: result,
        }
        exec(compile(ast.Module(body=[setup_function], type_ignores=[]), "setup_storage_vm.py", "exec"), namespace)
        result = namespace["setupStorageVm"](None)
        self.assertEqual(result["code"], 500)
        self.assertIn("필요 8192개, 사용 가능 4096개", result["val"])
        copy_image.assert_not_called()
        domain_command.run.assert_not_called()

        self.sysfs_value(free_pages, 8192)
        numa.check_numa_hugepages(xml_path, self.host_sysfs, meminfo)

    def test_ovs_management_interfaces_keep_their_virtualport_configuration(self):
        self.ovs = True
        for name in ("ccvm", "scvm"):
            with self.subTest(vm=name):
                root = self.render(name)
                self.assertEqual(root.find("./devices/interface/virtualport").get("type"), "openvswitch")
                self.assertFalse(root.findall(".//filterref"))

    def test_operator_filter_in_a_custom_template_is_preserved(self):
        for name in ("ccvm", "scvm"):
            with self.subTest(vm=name):
                template = self.root / "tools/xml-template" / (name + "-xml-template.xml")
                contents = template.read_text().replace("<!--management_network_bridge-->",
                    "<interface type='bridge'><source bridge='operator0'/>"
                    "<filterref filter='operator-restricted'/></interface>\n    <!--management_network_bridge-->")
                template.write_text(contents)
                root = self.render(name)
                self.assertEqual([item.get("filter") for item in root.findall(".//filterref")], ["operator-restricted"])


if __name__ == "__main__":
    unittest.main()
