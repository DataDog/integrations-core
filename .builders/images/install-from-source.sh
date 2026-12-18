#!/usr/bin/env bash
# Download, unzip, compile and install a package.
# Arguments to this script are passed directly to the configure script
# Required env variables:
# - DOWNLOAD_URL. Use `{{version}}` as a placeholder to be replaced by the actual version
# - VERSION
# - SHA256
# - RELATIVE_PATH. Set to the relative path in the archive where the source needs to built from.
#    Can also use the `{{version}}` placeholder for replacemnet.
# Optional:
# - CONFIGURE_SCRIPT: Alternative to the default ./configure
# - INSTALL_COMMAND: Specify a command for installation other than the default `make install`
# - PATCHES: Paths to patches to apply, relative to the patches folder

set -euxo pipefail

url=${DOWNLOAD_URL//'{{version}}'/${VERSION}}
relative_path=${RELATIVE_PATH//'{{version}}'/${VERSION}}
archive_name="$(basename ${url})"
workdir="/tmp/build-${archive_name}"
mkdir -p "${workdir}"

curl "${url}" -Lo "${workdir}/${archive_name}"
if [[ "$(uname -s)" == "Darwin" ]]; then
    echo "${SHA256}  ${workdir}/${archive_name}" | shasum -a 256 -c -
else
    echo "${SHA256}  ${workdir}/${archive_name}" | sha256sum -c -
fi
tar -C "${workdir}" -xf "${workdir}/${archive_name}"
pushd "${workdir}/${relative_path}"

for p in ${PATCHES:-}; do
    patch -p1 -i "${DD_MOUNT_DIR}/patches/${p}"
done

${CONFIGURE_SCRIPT:-./configure} "$@"
# macOS has no `nproc`
make -j "$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)"
${INSTALL_COMMAND:-make install}
popd
rm -rf "${workdir}"
