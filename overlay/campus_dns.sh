set -eu
exec 9>/run/vpnmgr-dns-recovery.lock
flock -n 9 || exit 0
# Do not retain the host Clash fake IP when Docker DNS wins the race.
for host in "$@"; do
    ip=$(timeout 3 getent -s dns ahostsv4 "$host" | awk 'NR==1{print $1}')
    case "$ip" in ""|198.18.*|198.19.*) exit 0;; esac
    ip -4 route get "$ip" | grep -q ' dev utun7 ' || exit 0
    printf '%s %s #vpnmgr-campus\n' "$ip" "$host"
done >/run/vpnmgr-campus
awk '$NF != "#vpnmgr-campus"' /etc/hosts > /run/vpnmgr-hosts
cat /run/vpnmgr-campus >> /run/vpnmgr-hosts
if ! cmp -s /etc/hosts /run/vpnmgr-hosts; then
    cat /run/vpnmgr-hosts >/etc/hosts
    kill -HUP "$(cat /run/danted.pid)"
fi
