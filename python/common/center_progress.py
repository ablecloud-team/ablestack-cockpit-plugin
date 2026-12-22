"""Update center completion and deployment identity together on a Cube host."""
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def update_properties(path, change):
    path = Path(path)
    with path.with_name(path.name + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settings = json.loads(path.read_text())
        change(settings)
        info = path.stat()
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
            draft = Path(stream.name)
            try:
                os.fchown(stream.fileno(), info.st_uid, info.st_gid)
                os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
                json.dump(settings, stream, indent=4)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(draft, path)
            finally:
                draft.unlink(missing_ok=True)
        return settings


def center_update(path, operation, identity=''):
    if operation == 'cloud-center-config':
        configuration = json.loads(identity)
        return update_properties(path, lambda settings: settings.update(cloud_center=configuration))

    def change(settings):
        boot = settings.setdefault('bootstrap', {})
        monitoring = settings.setdefault('monitoring', {})
        recorded = settings.setdefault('deployment_identity', {})
        if operation == 'scvm-redeploy':
            boot['scvm'] = 'false'
            recorded['scvm_redeploy'] = True
        elif operation == 'ccvm-redeploy':
            boot['ccvm'] = monitoring['wall'] = 'false'
        elif operation == 'wall-reconfigure':
            monitoring['wall'] = 'false'
        elif operation in ('scvm-complete', 'ccvm-complete'):
            kind = operation.split('-')[0]
            boot[kind] = 'true'
            if identity:
                recorded[kind] = identity
            else:
                recorded.pop(kind, None)
            if kind == 'scvm':
                recorded.pop('scvm_redeploy', None)
        elif operation == 'wall-complete':
            monitoring['wall'] = 'true'
        elif operation == 'shared-wall-complete':
            completion = json.loads(identity)
            center = settings.get('cloud_center', {})
            if (center.get('mode') != 'external' or center.get('registered') is not True or
                    center.get('url') != completion.pop('mold_url')):
                raise ValueError('기존 Mold 설정이 변경되었습니다. 모니터링센터 등록을 다시 확인해 주세요.')
            monitoring['shared_wall'] = completion
        else:
            raise ValueError('지원하지 않는 센터 상태 변경입니다.')

    return update_properties(path, change)


if __name__ == '__main__':
    operation, *args = sys.argv[1:]
    properties = Path(__file__).resolve().parents[2] / 'tools/properties/ablestack.json'
    center_update(properties, operation, *args)
    print(json.dumps({'code': 200}))
