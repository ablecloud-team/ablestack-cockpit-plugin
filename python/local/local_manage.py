#!/usr/bin/python3
import argparse
import re
import sys
import time
from pathlib import Path
sys.path.insert(0, "/usr/libexec/ablestack/node-agent")
from remote_session import RemoteHost
import subprocess
import os
import json
import concurrent.futures

from sh import python3
from ablestack import *

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from local_storage import configure_local_storage

json_file_path = pluginpath + "/tools/properties/cluster.json"
def openClusterJson():
    try:
        with open(json_file_path, 'r') as json_file:
            ret = json.load(json_file)
    except Exception as e:
        ret = createReturn(code=500, val='cluster.json read error')


    return ret

json_data = openClusterJson()

def parse_size(size_str):
    # 단위 변환 로직 (t → TB, g → GB, m → MB)
    import re
    match = re.match(r"[<>]?([\d.]+)([a-zA-Z]*)", size_str)
    if match:
        number, unit = match.groups()
        unit_mapping = {"t": "TB", "g": "GB", "m": "MB"}
        unit = unit_mapping.get(unit.lower(), unit)
        return f"{float(number):.2f}{unit}"
    return size_str

def run_command(command, ssh_client=None, ignore_errors=False, suppress_errors=True):
    """Run a shell command and return its output. Suppress or handle errors as specified."""
    try:
        if ssh_client:
            stdin, stdout, stderr = ssh_client.exec_command(command)
            stdout_str = stdout.read().decode()
            stderr_str = stderr.read().decode()

            # Suppress errors if specified
            if stderr_str and not suppress_errors:
                print(f"Error running command: {command}")
                print(stderr_str)
                if not ignore_errors:
                    raise Exception(f"Command failed: {command}")
            return stdout_str

        else:
            process = subprocess.Popen(
                command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            stdout, stderr = process.communicate()
            stdout_str = stdout.decode()
            stderr_str = stderr.decode()

            # Suppress errors if specified
            if process.returncode and not suppress_errors:
                print(f"Error running command: {command}")
                print(stderr_str)
                if not ignore_errors:
                    raise Exception(f"Command failed: {command}")

            # Return only stdout
            return stdout_str

    except Exception as e:
        if not ignore_errors:
            print(f"Error running command: {command}: {e}")
            raise

def connect_to_host(ip):
    """Use the enrolled node API; interactive root login is not required."""
    return RemoteHost(ip)


def create_local_disk(disks):
    try:
        configure_local_storage(disks)
        result = createReturn(code=200, val='로컬 스토리지 구성이 완료되었습니다.')
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        result = createReturn(code=500, val=str(error))
    print(result)

def local_disk_status():
    try:
        output = run_command("mount | grep -w '/mnt/glue'")
        if output:
            mount_path = output.strip().split()[2]
            status = "Health OK"
            code = 200
            pv = run_command("pvs | grep -w vg_glue | awk '{print $1}'").strip()
            vg = run_command("ls -al /dev/mapper/*vg_glue* | awk '{print $9}'").strip()
            size = run_command("lsblk | grep -w glue | awk '{print $4}'").strip()
        else:
            mount_path = "N/A"
            status = "Health Err"
            pv = "N/A"
            vg = "N/A"
            size = "N/A"
            code = 500  # 마운트 안 되어 있으면 실패 처리

        result = {
            "status" : status,
            "mount_path": mount_path,
            "pv" : pv,
            "vg" : vg,
            "size" : size
        }

        ret = createReturn(code=code, val=result)
        return print(json.dumps(json.loads(ret), indent=4))  # indent=4 적용

    except Exception as e:
        ret = createReturn(code=500, val=f"Failed Local Disk Check: {str(e)}")
        return print(json.dumps(json.loads(ret), indent=4))

def reset():
    try:
        vg_name_check = os.popen("pvs --noheadings -o vg_name 2>/dev/null | grep 'vg_glue' | uniq").read().strip().splitlines()
        if vg_name_check:
            disk_list = os.popen("pvs --noheadings -o pv_name,vg_name 2>/dev/null | grep 'vg_glue' | awk '{print $1}' | sed 's/[0-9]*$//'").read().strip().split("\n")
            disk = ",".join(disk_list)
            partition = f"{disk}1"
            run_command(f"umount -fl /mnt/glue",ignore_errors=True)
            run_command(f"lvremove -f /dev/vg_glue/lv_glue",ignore_errors=True)
            run_command(f"vgremove vg_glue",ignore_errors=True)
            run_command(f"pvremove -f {partition}",ignore_errors=True)
            run_command(f"echo -e 'd\nw\n' | fdisk {disk} >/dev/null 2>&1", ignore_errors=True)
            run_command(r"sed -i '/\/dev\/vg_glue/d; /^\s*$/d' /etc/fstab")

            subprocess.run(
            [
                'python3',
                f'{pluginpath}/python/ablestack_json/ablestackJson.py',
                'update',
                '--depth1', 'bootstrap',
                '--depth2', 'local_configure',
                '--value', 'false'
            ],
            check=True,
            stdout=subprocess.DEVNULL,  # 표준 출력 숨기기
            stderr=subprocess.DEVNULL   # 표준 오류 숨기기
            )

        ret = createReturn(code=200, val="Success Reset Local Disk")
        return print(json.dumps(json.loads(ret), indent=4))  # indent=4 적용

    except Exception as e:
        ret = createReturn(code=500, val=f"Failed Local Disk Check: {str(e)}")
        return print(json.dumps(json.loads(ret), indent=4))

def main():
    parser = argparse.ArgumentParser(description="Cluster configuration script")

    parser.add_argument('--create-local-disk', action='store_true', help='Flag to create Local Disk.')
    parser.add_argument('--disks', type=str, help='Comma-separated list of disk devices (e.g., /dev/sdb,/dev/sdc)')
    parser.add_argument('--local-disk-status', action='store_true', help='Check Local Disk status')
    parser.add_argument('--reset', action='store_true', help='Reset Local Disk')

    args = parser.parse_args()

    if len(sys.argv) == 1:
        parser.print_help()
        sys.exit(1)

    if args.create_local_disk:
        return create_local_disk(args.disks.split(',') if args.disks else [])

    if args.local_disk_status:
        local_disk_status()

    if args.reset:
        reset()

if __name__ == "__main__":
    main()
