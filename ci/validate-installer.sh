#!/usr/bin/env bash
set -euo pipefail
revision=53c84243fa867399fccfd05d2f9604ac53037cb4
validator=$(mktemp -d)
trap 'rm -rf -- "$validator"' EXIT
git init -q "$validator"
git -C "$validator" fetch -q --depth=1 https://github.com/ubports/installer-configs.git "$revision"
git -C "$validator" checkout -q --detach "$revision"
cp installer/beyond0lte.yml "$validator/v2/devices/"
cd "$validator"
npm ci --ignore-scripts --no-audit --no-fund
npm run validate -- v2/devices/beyond0lte.yml
