"""Settings for clusters managed by an existing Mold deployment."""
import json
from urllib.parse import urlsplit

EXISTING_CENTER_TYPES = ('ablestack-hci', 'ablestack-vm')


def external_url(value):
    if not isinstance(value, str):
        raise ValueError('기존 Mold의 HTTPS 주소를 입력해 주세요.')
    value = value.strip()
    try:
        if not value or len(value) > 2048 or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
            raise ValueError()
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.username is not None or url.password is not None
                or url.query or url.fragment or url.port == 0):
            raise ValueError()
    except ValueError:
        raise ValueError('계정 정보나 쿼리가 없는 기존 Mold의 HTTPS 주소를 입력해 주세요.') from None
    return value


def wall_dashboard_path(value):
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return ''
        if (len(value) <= 2048 and value.startswith('/') and not value.startswith('//')
                and not any(c.isspace() or ord(c) < 32 or c in '\\#' for c in value)):
            return value
    raise ValueError('Wall 대시보드 경로는 같은 서버의 경로와 쿼리로 입력해 주세요.')


def cloud_center(settings, cluster_type):
    saved = settings.get('cloud_center')
    if cluster_type not in EXISTING_CENTER_TYPES or not isinstance(saved, dict) or saved.get('mode') != 'external':
        return {'mode': 'local', 'url': '', 'name': '', 'registered': False}
    try:
        url = external_url(saved.get('url'))
    except ValueError:
        url = ''
    name = saved.get('name')
    center = {'mode': 'external', 'url': url, 'name': name.strip() if isinstance(name, str) else '',
              'registered': bool(url) and saved.get('registered') is True}
    try:
        if path := wall_dashboard_path(saved.get('wall_dashboard_path', '')):
            center['wall_dashboard_path'] = path
    except ValueError:
        pass
    return center


def require_local_center(adapter):
    if cloud_center(adapter.props(), adapter.cluster().get('type'))['mode'] == 'external':
        raise ValueError('기존 클라우드센터에 연결되어 있습니다. CCVM은 운영 클러스터에서 관리해 주세요.')


def external_configuration(body):
    url = external_url(body.get('url'))
    name = body.get('name', '')
    if not isinstance(name, str) or len(name.strip()) > 80 or any(ord(c) < 32 for c in name.strip()):
        raise ValueError('운영 클러스터 이름은 80자 이내로 입력해 주세요.')
    center = {'mode': 'external', 'url': url, 'name': name.strip(), 'registered': False}
    if path := wall_dashboard_path(body.get('wall_dashboard_path', '')):
        center['wall_dashboard_path'] = path
    return center


def configure_cloud_center(adapter, body):
    from workflows import update_center_progress

    profile = adapter.cluster()
    kind = profile.get('type')
    if kind not in EXISTING_CENTER_TYPES:
        raise ValueError('기존 클라우드센터 연결은 ABLESTACK-HCI와 ABLESTACK-VM에서 사용할 수 있습니다.')
    settings = adapter.props()
    current = cloud_center(settings, kind)
    action = body.get('action')
    if action == 'set-external':
        config = external_configuration(body)
        config['registered'] = current['url'] == config['url'] and current['registered']
        if config['url'] == current['url'] and 'wall_dashboard_path' not in body and 'wall_dashboard_path' in current:
            config['wall_dashboard_path'] = current['wall_dashboard_path']
    elif action == 'confirm-registration':
        if current['mode'] != 'external' or not current['url'] or current['url'] != body.get('url'):
            raise ValueError('기존 Mold 주소를 다시 확인해 주세요.')
        if body.get('confirmed') is not True:
            raise ValueError('기존 Mold에서 호스트 등록을 확인해 주세요.')
        if kind == 'ablestack-vm' and str(settings.get('bootstrap', {}).get('gfs_configure', '')).lower() != 'true':
            raise ValueError('GFS2 공유 스토리지 구성을 완료한 뒤 기존 Mold 등록을 확인해 주세요.')
        config = dict(current, registered=True)
    elif action == 'set-local':
        if profile.get('cloud_center', {}).get('mode') == 'external':
            raise ValueError('이 클러스터는 기존 클라우드센터 연결로 준비되었습니다. 로컬 CCVM에는 별도의 IP와 호스트 통신 등록이 필요합니다.')
        config = cloud_center({}, kind)
    else:
        raise ValueError('지원하지 않는 클라우드센터 설정입니다.')

    update_center_progress(adapter, 'cloud-center-config', json.dumps(config, ensure_ascii=False), local_last=True)
    return {'code': 200, 'val': config}
