"""Locate an existing SCVM definition and system disk for local recovery."""

from pathlib import Path
import stat
import xml.etree.ElementTree as ET


SCVM_IMAGE = Path("/var/lib/libvirt/images/scvm.qcow2")
SCVM_BACKUP = Path("/usr/share/ablestack/vmconfig/scvm/scvm.xml")


def saved_scvm_xml(plugin_root, image=None, backup=None):
    image = SCVM_IMAGE if image is None else image
    backup = SCVM_BACKUP if backup is None else backup
    try:
        image_info = image.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(image_info.st_mode) or image_info.st_size == 0:
        return None
    for path in (Path(plugin_root) / "tools/vmconfig/scvm/scvm.xml", backup):
        try:
            domain = ET.parse(path).getroot()
        except (FileNotFoundError, ET.ParseError):
            continue
        sources = domain.findall("devices/disk[@type='file'][@device='disk']/source")
        if domain.findtext("name") == "scvm" and any(source.get("file") == str(image) for source in sources):
            return path
    return None
