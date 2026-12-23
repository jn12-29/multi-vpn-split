# Restrict proxy-initiated TCP, including existing flows after a route change.
# Client control traffic, loopback (noVNC) and replies to proxy users stay local.
set -eu
for tool in iptables-nft ip6tables-nft; do
    for account in socks daemon; do
        rule=(-p tcp -m owner --uid-owner "$account" -m conntrack --ctdir ORIGINAL
              -m addrtype ! --dst-type LOCAL ! -o utun7 -j REJECT --reject-with tcp-reset)
        "$tool" -w 3 -C OUTPUT "${rule[@]}" 2>/dev/null ||
            "$tool" -w 3 -I OUTPUT 1 "${rule[@]}"
    done
done

# Some aTrust builds append the same DNS jump once per second. Compact only
# an uninterrupted tail of identical jumps in one nftables transaction.
if [ -e /etc/iptables-type ] && [ "$(cat /etc/iptables-type)" = nft ]; then
    count=$(iptables-nft -S OUTPUT | awk '
        $0 == "-A OUTPUT -j ATRUST_BLOCK_DNS" {n++; next}
        n {exit}
        END {if (n > 1 && $0 == "-A OUTPUT -j ATRUST_BLOCK_DNS") print n}
    ')
    if [ -n "$count" ]; then
        {
            echo '*filter'
            for ((i=0; i<count; i++)); do echo '-D OUTPUT -j ATRUST_BLOCK_DNS'; done
            echo '-A OUTPUT -j ATRUST_BLOCK_DNS'
            echo COMMIT
        } | iptables-nft-restore --noflush -w 3
    fi
fi
