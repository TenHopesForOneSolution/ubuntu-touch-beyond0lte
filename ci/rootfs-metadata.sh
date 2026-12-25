#!/usr/bin/env bash
# Prepare the standalone read-only rootfs after extracting both layers.
set -euo pipefail
root=$(realpath -e "${1:?expected staging directory}")
[[ $root != / && $root == */system ]]
cd "$root"

ping=usr/bin/ping
ptp=usr/lib/aarch64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper
journal=var/log/journal
debian=usr/lib/tmpfiles.d/debian.conf
for target in "$ping" "$ptp" "$journal" var/lib "$debian" etc/default/locale; do
    [[ $(realpath -e "$target") == "$root/$target" ]]
done
sha256sum --strict -c - <<EOF
3f7eefe3648fe627db88ed722ffec6f601eb98717c29de0f01e8acc347ce4b56  $ping
5c2055fdc955eb66ef3a5b1bac908725dd106d86597d10674eb75253de405e92  $ptp
d22fb3deb9b5683bacd5947d15e73140710caa0af4e530ff59fe5b6d80a82bd0  $debian
EOF

# Halium #1378 changes /var and /var/lib from 0755 to 0775. Restore the
# modes required by Noble before tmpfiles runs against the read-only image.
grep -Fxq 'q /var 0755 - - -' usr/lib/tmpfiles.d/var.conf
grep -Fxq 'd /var/lib 0755 - - -' usr/lib/tmpfiles.d/var.conf
chmod 0755 var var/lib

# UT ships two different locale files. Allow creation of the Debian link
# if missing, but leave the existing PAM defaults and system locale intact.
test -s etc/default/locale
sed -i 's|^L+ /etc/default/locale |L /etc/default/locale |' "$debian"
grep -Fxq 'L /etc/default/locale - - -  -  ../locale.conf' "$debian"

# The system-image pool drops four xattrs from the original Jenkins rootfs.
[[ $(stat -c '%u:%g:%a' "$journal") == 0:105:2755 ]]
grep -q '^adm:[^:]*:4:' etc/group
setcap cap_net_raw=ep "$ping"
setcap cap_net_bind_service,cap_net_admin,cap_sys_nice=ep "$ptp"
setfacl -m g:4:r-x,d:g:4:r-x "$journal"
