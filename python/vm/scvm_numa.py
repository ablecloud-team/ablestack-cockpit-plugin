"""Select host CPUs and memory for the SCVM's passed-through storage."""

from contextlib import contextmanager
from itertools import groupby
import logging
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET


PCI_ADDRESS = re.compile(r"(?:(?P<domain>[0-9a-f]{4}):)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")


def storage_pci_address(value):
    """Accept either lspci's short address or a full PCI domain address."""
    address = value.lower()
    match = PCI_ADDRESS.fullmatch(address)
    if not match:
        raise ValueError(f"PCI 주소 형식을 확인해 주세요. {value}")
    return address if match["domain"] is not None else f"0000:{address}"


def disk_pci_address(disk, sysfs):
    # Stable /dev/disk symlinks share the kernel block device name with sysfs.
    device = Path(disk).resolve(strict=True).name
    block = (sysfs / "class/block" / device).resolve(strict=True)
    for parent in block.parents:
        match = PCI_ADDRESS.fullmatch(parent.name)
        if match and match["domain"] is not None:
            return parent.name
    raise ValueError(f"{disk}의 상위 PCI 컨트롤러를 확인할 수 없습니다.")


def read_ascii(path):
    return path.read_text(encoding="ascii").strip()


def parse_list(value):
    """Read a Linux range list, with libvirt exclusions when present."""
    result = set()
    for part in value.split(","):
        exclude = part.startswith("^")
        start, separator, end = part.removeprefix("^").partition("-")
        first, last = int(start), int(end if separator else start)
        if first < 0 or last < first:
            raise ValueError(f"잘못된 CPU 또는 NUMA 노드 범위입니다. {part}")
        if exclude:
            result.difference_update(range(first, last + 1))
        else:
            result.update(range(first, last + 1))
    return result


def format_list(values):
    ranges = []
    for _, group in groupby(enumerate(sorted(values)), lambda item: item[1] - item[0]):
        consecutive = [value for _, value in group]
        first, last = consecutive[0], consecutive[-1]
        ranges.append(str(first) if first == last else f"{first}-{last}")
    return ",".join(ranges)


def storage_placement(disk_type, devices, sysfs):
    is_raid = disk_type == "raid_passthrough"
    if not devices:
        raise ValueError("패스스루 스토리지 장치가 선택되지 않았습니다.")

    nodes = set()
    unresolved = []
    for device in devices:
        try:
            pci = storage_pci_address(device) if is_raid else disk_pci_address(device, sysfs)
            node = int(read_ascii(sysfs / "bus/pci/devices" / pci / "numa_node"))
        except (OSError, RuntimeError, ValueError):
            node = -1
        if node < 0:
            unresolved.append(device)
        else:
            nodes.add(node)
    if unresolved:
        raise ValueError("NUMA 위치를 확인할 수 없는 장치가 있습니다. " + ", ".join(unresolved))

    online = parse_list(read_ascii(sysfs / "devices/system/cpu/online"))
    cpus = set()
    for node in sorted(nodes):
        node_cpus = parse_list(read_ascii(sysfs / "devices/system/node" / f"node{node}" / "cpulist")) & online
        if not node_cpus:
            raise ValueError(f"NUMA 노드 {node}에 온라인 CPU가 없습니다.")
        cpus.update(node_cpus)
    return nodes, cpus


def read_domain(source):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    return ET.parse(source, parser)


def parse_domain(xml):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    return ET.fromstring(xml, parser)


def write_domain(domain, path):
    ET.register_namespace("libosinfo", "http://libosinfo.org/xmlns/libvirt/domain/1.0")
    ET.indent(domain, space="  ")
    ET.ElementTree(domain).write(path, encoding="utf-8")


def has_numa_policy(domain):
    vcpu = domain.find("vcpu")
    return (domain.find("numatune") is not None or domain.find("cpu/numa") is not None
            or (vcpu is not None and vcpu.get("cpuset") is not None)
            or domain.find("cputune/vcpupin") is not None
            or domain.find("cputune/iothreadpin") is not None)


def apply_default_hugepage_numa(domain, sysfs):
    if (domain.find("memoryBacking/hugepages") is None
            or not (sysfs / "devices/system/node/node0/hugepages").is_dir()):
        return {}
    ET.SubElement(ET.SubElement(domain, "numatune"), "memory", mode="strict", nodeset="0")
    domain.find("vcpu").set("placement", "static")
    return {"numa_nodes": "0"}


def configure_storage_numa(xml_path, args, sysfs=Path("/sys")):
    # Preserve administrator-provided CPU and guest/host NUMA policies at deployment.
    domain = read_domain(xml_path).getroot()
    if has_numa_policy(domain):
        return {"numa_warning": "SCVM XML에 기존 CPU 고정 또는 NUMA 정책이 있어 해당 설정을 유지했습니다."}

    placement = {}
    if args.disk_type in ("raid_passthrough", "disk_passthrough"):
        devices = (args.raid_passthrough_list if args.disk_type == "raid_passthrough"
                   else args.disk_passthrough_list)
        placement = apply_storage_numa(domain, args.cpu, args.disk_type, devices, sysfs)

    if not placement:
        placement = apply_default_hugepage_numa(domain, sysfs)
    if "numa_nodes" in placement:
        write_domain(domain, xml_path)
    return placement


def apply_storage_numa(domain, cpu, disk_type, devices, sysfs):
    try:
        nodes, cpus = storage_placement(disk_type, devices, sysfs)
    except (OSError, RuntimeError, ValueError) as error:
        return {"numa_warning": f"SCVM NUMA 자동 배치를 생략했습니다. {error}"}

    cpuset = format_list(cpus)
    nodeset = format_list(nodes)
    cputune = domain.find("cputune")
    if cputune is None:
        cputune = ET.SubElement(domain, "cputune")
    for pin in cputune.findall("vcpupin"):
        cputune.remove(pin)
    for index in range(cpu):
        ET.SubElement(cputune, "vcpupin", vcpu=str(index), cpuset=cpuset)
    if disk_type == "disk_passthrough":
        driver = domain.find("devices/controller[@type='scsi'][@index='0']/driver")
        if driver is not None and driver.get("iothread"):
            thread = driver.get("iothread")
            pin = cputune.find(f"iothreadpin[@iothread='{thread}']")
            if pin is None:
                pin = ET.SubElement(cputune, "iothreadpin", iothread=thread)
            pin.set("cpuset", cpuset)
    numatune = domain.find("numatune")
    if numatune is None:
        numatune = ET.SubElement(domain, "numatune")
    memory = numatune.find("memory")
    if memory is None:
        memory = ET.SubElement(numatune, "memory")
    memory.attrib.update(mode="strict", nodeset=nodeset)
    memory.attrib.pop("placement", None)
    domain.find("vcpu").set("placement", "static")

    return {"numa_nodes": nodeset, "numa_cpus": cpuset}


def xml_storage_devices(domain, sysfs):
    disks = [source.get("dev") for source in domain.findall("devices/disk[@type='block'][@device='disk']/source")
             if source.get("dev")]
    if disks:
        return "disk_passthrough", disks

    controllers = []
    for address in domain.findall("devices/hostdev[@type='pci']/source/address"):
        pci = "{:04x}:{:02x}:{:02x}.{:x}".format(
            *(int(address.get(field, "0"), 16) for field in ("domain", "bus", "slot", "function")))
        device_class = int(read_ascii(sysfs / "bus/pci/devices" / pci / "class"), 16)
        if device_class >> 16 == 1:
            controllers.append(pci)
    return ("raid_passthrough", controllers) if controllers else (None, [])


def resize_scvm_domain(domain, cpu, memory_gib, sysfs=Path("/sys")):
    if not (cpu or memory_gib) or (cpu or 0) < 0 or (memory_gib or 0) < 0:
        raise ValueError("변경할 CPU 또는 메모리 용량을 확인해 주세요.")
    if domain.findtext("name") != "scvm":
        raise ValueError("SCVM 도메인 XML을 확인해 주세요.")

    vcpu = domain.find("vcpu")
    if vcpu is None:
        raise ValueError("SCVM XML의 vCPU 설정을 확인해 주세요.")
    old_cpu = int(vcpu.text)
    update_cpu = bool(cpu)
    cpu = cpu or old_cpu
    if domain.find("cpu/numa") is not None or domain.find("numatune/memnode") is not None:
        raise ValueError("게스트 NUMA 셀이 지정되어 있습니다. 셀별 CPU와 메모리 설정을 함께 조정해 주세요.")
    if cpu != old_cpu and domain.find("vcpus") is not None:
        raise ValueError("개별 vCPU 핫플러그 설정을 확인해 주세요.")
    vcpu.text = str(cpu)
    if update_cpu and "current" in vcpu.attrib:
        vcpu.set("current", str(cpu))
    topology = domain.find("cpu/topology")
    if cpu != old_cpu and topology is not None:
        per_socket = 1
        for field in ("dies", "clusters", "cores", "threads"):
            per_socket *= int(topology.get(field, "1"))
        if cpu % per_socket == 0:
            topology.set("sockets", str(cpu // per_socket))
        else:
            topology.attrib.update({field: "1" for field in topology.attrib})
            topology.set("cores", str(cpu))
    if memory_gib:
        for name in ("memory", "currentMemory"):
            item = domain.find(name)
            if item is None:
                item = ET.SubElement(domain, name)
            item.set("unit", "GiB")
            item.text = str(memory_gib)

    try:
        disk_type, devices = xml_storage_devices(domain, sysfs)
        placement = apply_storage_numa(domain, cpu, disk_type, devices, sysfs) if disk_type else {}
    except (OSError, ValueError) as error:
        placement = {"numa_warning": f"SCVM NUMA 위치를 다시 확인하지 못했습니다. {error}"}
    if not placement and not has_numa_policy(domain):
        placement = apply_default_hugepage_numa(domain, sysfs)
    if "numa_nodes" not in placement:
        cputune = domain.find("cputune")
        if cputune is not None:
            previous_cpus = set()
            for pin in cputune.findall("vcpupin"):
                previous_cpus.update(parse_list(pin.get("cpuset")))
                if int(pin.get("vcpu")) >= cpu:
                    cputune.remove(pin)
            if previous_cpus:
                for index in range(old_cpu, cpu):
                    ET.SubElement(cputune, "vcpupin", vcpu=str(index), cpuset=format_list(previous_cpus))
        memory_policy = domain.find("numatune/memory")
        if memory_policy is not None and memory_policy.get("mode") == "strict" and memory_policy.get("nodeset"):
            placement["numa_nodes"] = memory_policy.get("nodeset")
    return placement


def xml_kib(value, unit):
    unit = unit.lower()
    size = int(value)
    if unit in ("b", "bytes"):
        return (size + 1023) // 1024
    for index, prefix in enumerate("kmgt"):
        if unit in (prefix, prefix + "ib"):
            return size * (1024 ** index)
        if unit == prefix + "b":
            return (size * (1000 ** (index + 1)) + 1023) // 1024
    raise ValueError(f"SCVM XML 메모리 단위를 확인해 주세요. {unit}")


def meminfo_values(path):
    return dict(line.split(":", 1) for line in read_ascii(path).splitlines() if ":" in line)


def hugepage_requirement(domain, sysfs, meminfo_path):
    policy = domain.find("numatune/memory")
    hugepages = domain.find("memoryBacking/hugepages")
    memory = domain.find("memory")
    nodeset = policy.get("nodeset") if policy is not None and policy.get("mode") == "strict" else None
    if hugepages is None or memory is None:
        return None
    pages = hugepages.findall("page")
    if len(pages) > 1 or (pages and pages[0].get("nodeset")) or domain.find("numatune/memnode") is not None:
        return None

    default_page_kib = int(meminfo_values(meminfo_path)["Hugepagesize"].split()[0])
    page_kib = xml_kib(pages[0].get("size"), pages[0].get("unit", "KiB")) if pages else default_page_kib
    if page_kib <= 0:
        raise ValueError("SCVM HugePage 크기를 확인해 주세요.")
    memory_kib = xml_kib(memory.text, memory.get("unit", "KiB"))
    required = (memory_kib + page_kib - 1) // page_kib
    pool_name = f"hugepages-{page_kib}kB"
    global_pool = sysfs / "kernel/mm/hugepages" / pool_name
    if nodeset:
        pools = [sysfs / "devices/system/node" / f"node{node}" / "hugepages" / pool_name
                 for node in sorted(parse_list(nodeset))]
    else:
        pools = [global_pool]
    return required, page_kib, nodeset, pools, global_pool if page_kib != default_page_kib else None


def free_hugepages(nodeset, pools, meminfo_path, global_pool):
    if global_pool is None:
        meminfo = meminfo_values(meminfo_path)
        unreserved = int(meminfo["HugePages_Free"]) - int(meminfo["HugePages_Rsvd"])
    else:
        unreserved = int(read_ascii(global_pool / "free_hugepages")) - int(read_ascii(global_pool / "resv_hugepages"))
    if not nodeset:
        return max(0, unreserved)
    local_free = 0
    for pool in pools:
        try:
            local_free += int(read_ascii(pool / "free_hugepages"))
        except FileNotFoundError:
            continue
    return max(0, min(local_free, unreserved))


@contextmanager
def reserve_scvm_hugepages(domain, sysfs=Path("/sys"), meminfo_path=Path("/proc/meminfo")):
    requirement = hugepage_requirement(domain, sysfs, meminfo_path)
    if requirement is None:
        yield {}
        return

    required, page_kib, nodeset, pools, global_pool = requirement
    changes = []
    try:
        for pool in pools:
            missing = required - free_hugepages(nodeset, pools, meminfo_path, global_pool)
            if missing <= 0:
                break
            path = pool / "nr_hugepages"
            try:
                original = int(read_ascii(path))
            except FileNotFoundError:
                continue
            changes.append((pool, original, original + missing))
            path.write_text(str(original + missing), encoding="ascii")

        available = free_hugepages(nodeset, pools, meminfo_path, global_pool)
        if available < required:
            location = f"NUMA 노드 {nodeset}" if nodeset else "호스트"
            raise ValueError(
                f"SCVM {location}에서 {page_kib}KiB HugePage가 부족합니다. "
                f"필요 {required}개, 사용 가능 {available}개."
            )
        yield {"hugepage_size_kib": page_kib, "hugepages_required": required}
    except BaseException:
        # Roll back only pages this operation added and which are still free.
        for pool, original, requested in reversed(changes):
            try:
                path = pool / "nr_hugepages"
                current = int(read_ascii(path))
                free = int(read_ascii(pool / "free_hugepages"))
                if original < current <= requested and free >= current - original:
                    path.write_text(str(original), encoding="ascii")
            except (OSError, ValueError):
                logging.warning("SCVM HugePage 복구 중 오류가 발생했습니다. %s", pool, exc_info=True)
        raise


if __name__ == "__main__":
    # The libvirt prepare hook also covers autostart after a reboot.
    try:
        with reserve_scvm_hugepages(parse_domain(sys.stdin.read())):
            pass
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        sys.exit(f"SCVM HugePage 할당 실패: {error}")
