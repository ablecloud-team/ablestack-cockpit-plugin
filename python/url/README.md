#스토리지 및 클라우드 센터 관련 연결 주소를 생성 기능 개발
스토리지 및 클라우드 센터 관련 연결 주소를 생성하기 위한 기능입니다.

##사용법
```shell
# python3 python/url/create_address.py {cloudCenterVm, cloudCenter, storageCenter, storageCenterVm} [-H]
-H 옵션: 줄바꿈이 된 사람이 읽기 편한 json으로 출력
```

##예시
python3 python/url/create_address.py storageCenterVm

```json
{
  "code": 200,
  "val": "https://10.10.0.102:19090",
  "name": "storageCenterVm",
  "type": "str"
}
```

python3 python/url/create_address.py storageCenter

```json
{
  "code": 500,
  "val": "ceph mgr module is not activated.",
  "name": "storageCenter",
  "type": "str"
}
```


##기타
클라우드센터 관리 페이지 바로가기는 `https://<CCVM IP>:18443`을 사용합니다.
Wall 모니터링센터 바로가기는 `https://<CCVM IP>:18081/login`을 사용합니다.
CCVM 내부의 Mold API 호출은 `http://127.0.0.1:8080/client/api`를 사용합니다.
