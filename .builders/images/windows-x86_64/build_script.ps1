$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

. C:\helpers.ps1

# The librdkafka version needs to stay in sync with the confluent-kafka version,
# thus we extract the version from the requirements file
$kafka_version = Get-Content 'C:\mnt\requirements.in' | perl -nE 'say/^\D*(\d+\.\d+\.\d+)\D*$/ if /confluent-kafka==/'
Write-Host "Will build librdkafka $kafka_version"

# Download and unpack the source
Get-RemoteFile `
  -Uri "https://github.com/confluentinc/librdkafka/archive/refs/tags/v${kafka_version}.tar.gz" `
  -Path "librdkafka-${kafka_version}.tar.gz" `
  -Hash '14972092e4115f6e99f798a7cb420cbf6daa0c73502b3c52ae42fb5b418eea8f'
7z x "librdkafka-${kafka_version}.tar.gz" -o"C:\"
7z x "C:\librdkafka-${kafka_version}.tar" -o"C:\librdkafka"
Remove-Item "librdkafka-${kafka_version}.tar.gz"

# Build librdkafka
# Based on this job from upstream:
# https://github.com/confluentinc/librdkafka/blob/cb8c19c43011b66c4b08b25e5150455a247e1ff3/.semaphore/semaphore.yml#L265
# Install vcpkg
$triplet = "x64-windows"
$vcpkg_dir = "C:\vcpkg"
$librdkafka_dir = "C:\librdkafka\librdkafka-${kafka_version}"
# Pinned to the vcpkg commit that switched the openssl port to 3.5.10 (it also has the curl 8.23.0 port entry)
$desired_commit = "d7174ea7ca8398c3aa270ce7d8e48470913fd71b"

# Clone and configure vcpkg
if (-Not (Test-Path -Path "$vcpkg_dir\.git")) {
    git clone https://github.com/Microsoft/vcpkg.git $vcpkg_dir
}

Set-Location $vcpkg_dir
git checkout $desired_commit

Write-Host "Bootstrapping vcpkg..."
.\bootstrap-vcpkg.bat

# Apply the same patches as the Linux and macOS builders, which pass them to install-from-source.sh
foreach ($patch in 'librdkafka-fix-coord-request-uaf.patch', 'librdkafka-fix-offsetfetch-null-cgrp.patch') {
    git -C $librdkafka_dir apply --verbose "C:\mnt\patches\$patch"
}

# Get deps
Set-Location "$librdkafka_dir"
# Patch the the vcpkg manifest to to override the OpenSSL version and CURL version
python C:\update_librdkafka_manifest.py vcpkg.json --set-version openssl:${Env:OPENSSL_VERSION} --set-version curl:${Env:CURL_VERSION}

C:\vcpkg\vcpkg integrate install
C:\vcpkg\vcpkg --feature-flags=versions install --triplet $triplet
# Build
& .\win32\msbuild.ps1 -platform x64

# Copy outputs to where they can be found
# This is partially inspired by
# https://github.com/confluentinc/librdkafka/blob/cb8c19c43011b66c4b08b25e5150455a247e1ff3/win32/package-zip.ps1
$toolset = "v142"
$platform = "x64"
$config = "Release"
$srcdir = "win32\outdir\${toolset}\${platform}\$config"
$bindir = "C:\bin"
$libdir = "C:\lib"
$includedir = "C:\include"

Copy-Item "${srcdir}\librdkafka.dll","${srcdir}\librdkafkacpp.dll",
"${srcdir}\libcrypto-3-x64.dll","${srcdir}\libssl-3-x64.dll",
"${srcdir}\zlib1.dll","${srcdir}\zstd.dll","${srcdir}\libcurl.dll" -Destination $bindir
Copy-Item "${srcdir}\librdkafka.lib","${srcdir}\librdkafkacpp.lib" -Destination $libdir

New-Item -Path $includedir\librdkafka -ItemType Directory
Copy-Item -Path ".\src\*" -Filter *.h -Destination $includedir\librdkafka

# confluent-kafka's C extension reads offset commit metadata with strdup() although it is not
# NUL-terminated. Build the extension from a patched copy of the sdist instead of the PyPI one.
$confluent_kafka_src = "C:\confluent_kafka-${kafka_version}"
Get-RemoteFile `
  -Uri "https://files.pythonhosted.org/packages/source/c/confluent-kafka/confluent_kafka-${kafka_version}.tar.gz" `
  -Path "C:\confluent_kafka-${kafka_version}.tar.gz" `
  -Hash '619d10d1d77c9821ba913b3e42a33ade7f889f3573c7f3c17b57c3056e3310f5'
7z x "C:\confluent_kafka-${kafka_version}.tar.gz" -o"C:\"
7z x "C:\confluent_kafka-${kafka_version}.tar" -o"C:\"
Remove-Item "C:\confluent_kafka-${kafka_version}.tar.gz","C:\confluent_kafka-${kafka_version}.tar"
git -C $confluent_kafka_src apply --verbose "C:\mnt\patches\confluent-kafka-fix-metadata-overread.patch"
(Get-Content 'C:\mnt\requirements.in') -replace '^confluent-kafka==.*', "confluent-kafka @ file:///C:/confluent_kafka-${kafka_version}" |
  Set-Content 'C:\mnt\requirements.in'

