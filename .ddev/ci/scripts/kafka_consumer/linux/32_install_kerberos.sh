#!/bin/bash

set -ex

# Try the runner image's package index first to avoid an unnecessary mirror refresh.
apt_install() {
  if sudo timeout 120 apt-get install "$@"; then
    return
  fi
  if ! sudo timeout 60 apt-get update; then
    sleep 10
    sudo timeout 60 apt-get update || return 1
  fi
  sudo timeout 120 apt-get install "$@" || return 1
}

# Install librdkafka's SASL and curl headers here so configure --install-deps
# does not run its own unbounded apt calls.
apt_install -y --no-install-recommends build-essential libkrb5-dev libzstd-dev wget software-properties-common lsb-release gcc make python3 python3-pip python3-dev libsasl2-modules-gssapi-mit krb5-user libsasl2-dev libcurl4-openssl-dev

# Install librdkafka from source since no binaries are available for the distribution we use on the CI:
LIBRDKAFKA_VERSION="v2.16.0"
LIBRDKAFKA_SHA256="e6b61de61d3282879a88e4ee3d9f634a8b05bf78a9198dfc25c4820c0c9ed231"
LIBRDKAFKA_TARBALL="${LIBRDKAFKA_VERSION}.tar.gz"
# Test against the same librdkafka the Agent ships: apply the PATCHES from .builders/images/linux-*/build_script.sh
LIBRDKAFKA_PATCHES_DIR="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)/.builders/patches"
LIBRDKAFKA_PATCHES="librdkafka-fix-coord-request-uaf.patch librdkafka-fix-offsetfetch-null-cgrp.patch"

wget "https://github.com/confluentinc/librdkafka/archive/refs/tags/${LIBRDKAFKA_TARBALL}"
echo "${LIBRDKAFKA_SHA256}  ${LIBRDKAFKA_TARBALL}" | sha256sum -c -
tar -xzf "${LIBRDKAFKA_TARBALL}"
cd "librdkafka-${LIBRDKAFKA_VERSION#v}"
for patch in ${LIBRDKAFKA_PATCHES}; do
    patch -p1 -i "${LIBRDKAFKA_PATCHES_DIR}/${patch}"
done
sudo ./configure --install-deps --prefix=/usr
make
sudo make install

set +ex
