#!/usr/bin/env bash
# system-image repacks rootfs #200 without xattrs. Restore only the four
# attributes present in the original Jenkins-based S10e system image.
set -euo pipefail
root=$(realpath -e "${1:?expected staging directory}")
[[ $root != / && $root == */system ]]
cd "$root"

ping=usr/bin/ping
ptp=usr/lib/aarch64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper
journal=var/log/journal
for target in "$ping" "$ptp" "$journal"; do
    [[ $(realpath -e "$target") == "$root/$target" ]]
done
sha256sum --strict -c - <<EOF
3f7eefe3648fe627db88ed722ffec6f601eb98717c29de0f01e8acc347ce4b56  $ping
5c2055fdc955eb66ef3a5b1bac908725dd106d86597d10674eb75253de405e92  $ptp
EOF
[[ $(stat -c '%u:%g:%a' "$journal") == 0:105:2755 ]]
grep -q '^adm:[^:]*:4:' etc/group
setcap cap_net_raw=ep "$ping"
setcap cap_net_bind_service,cap_net_admin,cap_sys_nice=ep "$ptp"
setfacl -m g:4:r-x,d:g:4:r-x "$journal"
