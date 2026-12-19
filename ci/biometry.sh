#!/usr/bin/env bash
# Run in an ephemeral Noble ARM64 container on GitHub Actions.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && $(dpkg --print-architecture) == arm64 ]]
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends ca-certificates curl git

mkdir /build
cd /build
while read -r hash path; do
    deb=${path##*/}
    curl -fsSL --retry 3 "https://repo.ubports.com/pool/main/$path" -o "$deb"
    echo "$hash  $deb" | sha256sum --strict -c -
done < /ci/biometry.sha256
apt-get install -y --no-install-recommends ./*.deb build-essential cmake cmake-extras \
    google-mock libgtest-dev libapparmor-dev libboost-test-dev libelf-dev \
    libboost-filesystem-dev libboost-program-options-dev libdbus-1-dev \
    libsqlite3-dev nlohmann-json3-dev pkgconf qtbase5-dev qtdeclarative5-dev \
    qtdeclarative5-dev-tools systemd-dev

# Direct child of rootfs 200's 8160296: only the credential resolver and
# libapparmor linkage change. Keep the existing Hybris backend and ABI.
commit=3bde09047afb05e6c620dba8c4b5f7d54f370f5d
git init -q src
git -C src fetch --depth=1 https://gitlab.com/ubports/development/core/biometryd.git "$commit"
git -C src checkout --detach "$commit"
git -C src apply /ci/biometry.patch

export DEB_BUILD_MAINT_OPTIONS='hardening=+all optimize=-lto'
export CXXFLAGS="$(dpkg-buildflags --get CPPFLAGS) $(dpkg-buildflags --get CXXFLAGS)"
export LDFLAGS="$(dpkg-buildflags --get LDFLAGS)"
cmake -S src -B build -DCMAKE_INSTALL_PREFIX=/usr -DWITH_HYBRIS=ON -DDEB_TARGET_ARCH=arm64
cmake --build build --parallel 3 --target biometry
lib=libbiometry.so.2.0.0
strip --strip-unneeded "build/src/biometry/$lib"
readelf -d "build/src/biometry/$lib" > dynamic
grep -F 'Library soname: [libbiometry.so.2]' dynamic
grep -F 'Shared library: [libapparmor.so.1]' dynamic

# Exercise the resolver with in-memory D-Bus messages only.
g++ -std=c++17 -Isrc/src -Isrc/include -Ibuild/include \
    /ci/biometry-test.cpp src/src/biometry/{application,user}.cpp \
    $(pkg-config --cflags --libs dbus-cpp dbus-1 process-cpp libapparmor) \
    -pthread -o test-resolver
./test-resolver
install -m644 "build/src/biometry/$lib" "/result/$lib"
