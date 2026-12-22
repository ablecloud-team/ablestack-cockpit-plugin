#!/usr/bin/env bash
set -Ee -o pipefail

test -s /root/.ssh/authorized_keys
policy=/etc/ssh/sshd_config.d/00-ablestack-root-key.conf
staging=$(mktemp -d /etc/ssh/.ablestack-root-ssh.XXXXXX)
trap 'rm -rf -- "$staging"' EXIT
printf 'PermitRootLogin prohibit-password\n' > "$staging/policy"
chmod 0644 "$staging/policy"
if [ -e "$policy" ]; then
    cp -p -- "$policy" "$staging/previous"
fi
mv -- "$staging/policy" "$policy"
restore_policy() {
    if [ -e "$staging/previous" ]; then
        mv -- "$staging/previous" "$policy"
    else
        rm -f -- "$policy"
    fi
}

if ! /usr/sbin/sshd -t ||
   ! effective=$(/usr/sbin/sshd -T -C user=root,host=localhost,addr=127.0.0.1) ||
   ! grep -E -qx 'permitrootlogin (prohibit-password|without-password)' <<< "$effective" ||
   ! grep -Fxq 'pubkeyauthentication yes' <<< "$effective" ||
   ! grep -Fxq 'usepam yes' <<< "$effective"; then
    restore_policy
    echo 'SCVM·CCVM root SSH 키 인증 설정을 검증하지 못했습니다.' >&2
    exit 1
fi
if systemctl is-active --quiet sshd && ! systemctl reload sshd; then
    restore_policy
    exit 1
fi

# A locked password with current aging information still permits public-key SSH.
/usr/sbin/usermod --password '!' root
/usr/bin/chage --lastday "$(date -u +%F)" --maxdays -1 --inactive -1 --expiredate -1 root
