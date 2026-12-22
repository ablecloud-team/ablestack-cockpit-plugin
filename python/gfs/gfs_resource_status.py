import xml.etree.ElementTree as ET
import json
from sh import pcs
from ablestack import *
import ipaddress


def node_sort_key(item):
    value = item['node_name']
    try:
        return (0, int(ipaddress.IPv4Address(value)))
    except ipaddress.AddressValueError:
        return (1, value)


def parse_and_serialize_resources():
    try:
        # Fetch XML from pcs command
        xml_string = pcs('status', 'xml')
        root = ET.fromstring(xml_string)

        # List to store resources categorized by nodes
        categorized_resources = {
            "fence_resources": [],
            "glue_locking_resources": [],
            "glue_gfs_resources": []
        }

        node_history_data = []
        nodes_info = []

        # 노드 정보 가져오기 (순서 유지)
        for node in root.findall(".//nodes/node"):
            node_attributes = {attr: node.get(attr) for attr in node.keys()}
            nodes_info.append(node_attributes)

        for node in root.findall(".//node_history/node"):
            node_name = node.get("name")
            resource_histories = []

            for resource in node.findall(".//resource_history"):
                resource_id = resource.get("id")
                operations = []

                seen_calls = set()
                for operation in resource.findall(".//operation_history"):
                    operation_data = {attr: operation.get(attr) for attr in operation.keys()}
                    if operation_data["task"] != "probe" and operation_data["call"] not in seen_calls:
                        seen_calls.add(operation_data["call"])
                        operations.append(operation_data)

                resource_histories.append({
                    "resource_id": resource_id,
                    "operations": operations
                })

            node_history_data.append({
                "node_name": node_name,
                "resource_histories": resource_histories
            })

        # IP 정렬
        node_history_data = sorted(node_history_data, key=node_sort_key)

        for resource in root.findall("./resources//resource"):
            resource_id = resource.get("id", "").split(":", 1)[0]
            if resource_id.startswith("fence-"):
                category = "fence_resources"
            elif resource_id in ("glue-dlm", "glue-lvmlockd"):
                category = "glue_locking_resources"
            elif resource_id.startswith("glue-gfs"):
                category = "glue_gfs_resources"
            else:
                continue
            members = [node.get("name") for node in resource.findall("./node")] or ["N/A"]
            categorized_resources[category].extend(dict(resource.attrib, id=resource_id, node_name=name) for name in members)

        result = {
            "nodes_info": nodes_info,
            "resources": categorized_resources,
            "node_history": node_history_data
        }

        ret = createReturn(code=200, val=result)
        return print(json.dumps(json.loads(ret), indent=4))

    except Exception as e:
        ret = createReturn(code=500, val=f"PCS Not Configured: {str(e)}")
        return print(json.dumps(json.loads(ret), indent=4))

# Execute the function and print JSON output
if __name__ == "__main__":
    parse_and_serialize_resources()
