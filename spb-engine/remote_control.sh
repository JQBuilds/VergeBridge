#!/bin/sh
# spb-control-version: 2
set -eu
umask 077
base="$HOME/.config/ssh-proxy-bridge"
op=${1-}
token=${2-}
port=${3-}
rules=${4-}
tunnel_port=${5-}
case "$rules" in *[!a-zA-Z0-9.,:-]*) echo 'Invalid direct domains' >&2; exit 2 ;; esac
[ "${#rules}" -le 8192 ] || exit 2
case "$token" in *[!a-zA-Z0-9-]*|'') echo 'Invalid owner token' >&2; exit 2 ;; esac
mkdir -p "$base"
if ! mkdir "$base/guard" 2>/dev/null; then
    echo 'Proxy state is busy; retry shortly' >&2
    exit 3
fi
trap 'rmdir "$base/guard" 2>/dev/null || :' EXIT
trap 'exit 1' HUP INT TERM
owner='' oldport=0 expiry=0
if [ -r "$base/state" ]; then
    read -r owner oldport expiry oldrules < "$base/state" || :
fi
case "$expiry" in *[!0-9]*|'') expiry=0 ;; esac
now=$(date +%s)
case "$op" in
    on|refresh)
        case "$port" in *[!0-9]*|'') echo 'Invalid port' >&2; exit 2 ;; esac
        [ "$port" -ge 1024 ] && [ "$port" -le 65535 ] || exit 2
        if [ -n "$tunnel_port" ]; then
            case "$tunnel_port" in *[!0-9]*) echo 'Invalid tunnel port' >&2; exit 2 ;; esac
            [ "$tunnel_port" -ge 1024 ] && [ "$tunnel_port" -le 65535 ] || exit 2
        fi
        if [ "$op" = on ] && [ "$expiry" -gt "$now" ] && [ "$owner" != "$token" ]; then
            echo 'Another Proxy Bridge instance is active; use Restore Direct first' >&2
            exit 4
        fi
        if [ "$op" = refresh ] && [ "$owner" != "$token" ]; then
            echo 'Proxy ownership was released by another session' >&2
            exit 5
        fi
        until=$((now + 45))
        if [ -n "$tunnel_port" ]; then
            printf '%s %s %s\n' "$token" "$tunnel_port" "$until" > "$base/tunnel.$token.tmp"
            mv -f "$base/tunnel.$token.tmp" "$base/tunnel"
        else
            rm -f "$base/tunnel"
        fi
        printf '%s %s %s %s\n' "$token" "$port" "$until" "$rules" > "$base/state.$token.tmp"
        mv -f "$base/state.$token.tmp" "$base/state"
        ;;
    off)
        if [ "$token" = force ] || [ "$owner" = "$token" ]; then
            rm -f "$base/state" "$base/tunnel"
        fi
        ;;
    *) echo 'Unknown operation' >&2; exit 2 ;;
esac
