from __future__ import annotations

import argparse
import csv
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fnmatch import fnmatch
from pathlib import Path
from typing import NamedTuple
from zipfile import ZipFile

from utils import iter_wheels, wheel_supports_macos


MACOS_DDTRACE_LIBDDWAF_PATTERN = 'ddtrace/appsec/_ddwaf/libddwaf/*/lib/libddwaf.dylib'
ORIGIN_RPATH_ENTRY = re.compile(r'\$(?:ORIGIN|\{ORIGIN\})(?P<subdir>/.*)?')


def find_patterns_in_wheel(wheel: Path, patterns: list[str]) -> list[str]:
    """Returns all found files inside `wheel` that match the given glob-style pattern"""
    with ZipFile(wheel) as zf:
        names = zf.namelist()

    return [name for name in names for pat in patterns if fnmatch(name, pat)]


class WheelName(NamedTuple):
    """Helper class to manipulate wheel names."""

    # Note: this implementation ignores build tags (it drops them on parsing)
    name: str
    version: str
    python_tag: str
    abi_tag: str
    platform_tag: str

    @classmethod
    def parse(cls, wheel_name: str):
        name, _ext = os.path.splitext(wheel_name)
        parts = name.split('-')
        if len(parts) == 6:
            parts.pop(2)
        return cls(*parts)

    def __str__(self):
        return '-'.join([self.name, self.version, self.python_tag, self.abi_tag, self.platform_tag]) + '.whl'


def _strip_macos_ddtrace_libddwaf(wheel: Path) -> list[str]:
    if WheelName.parse(wheel.name).name != 'ddtrace':
        return []

    removed = find_patterns_in_wheel(wheel, [MACOS_DDTRACE_LIBDDWAF_PATTERN])

    if not removed:
        return []

    removed_set = set(removed)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=wheel.parent, suffix='.whl', delete=False) as temp_file:
            temp_path = Path(temp_file.name)

        with ZipFile(wheel) as source, ZipFile(temp_path, 'w') as destination:
            for info in source.infolist():
                if info.filename in removed_set:
                    continue

                contents = source.read(info)
                if info.filename.endswith('.dist-info/RECORD'):
                    record = io.StringIO(contents.decode('utf-8'), newline='')
                    updated_record = io.StringIO(newline='')
                    writer = csv.writer(updated_record, lineterminator='\n')
                    writer.writerows(row for row in csv.reader(record) if not row or row[0] not in removed_set)
                    contents = updated_record.getvalue().encode('utf-8')

                destination.writestr(info, contents)

        shutil.copymode(wheel, temp_path)
        os.replace(temp_path, wheel)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    return removed


def _find_record_references(wheel: Path, pattern: str) -> list[str]:
    with ZipFile(wheel) as archive:
        references: list[str] = []
        for record_path in (name for name in archive.namelist() if name.endswith('.dist-info/RECORD')):
            with archive.open(record_path) as record_file:
                record = io.TextIOWrapper(record_file, encoding='utf-8')
                references.extend(row[0] for row in csv.reader(record) if row and fnmatch(row[0], pattern))
    return references


def check_unacceptable_files(
    wheel: Path,
    invalid_file_patterns: list[str],
):
    """Check if a wheel contains any unacceptable files and exit if found."""
    unacceptable_files = find_patterns_in_wheel(wheel, invalid_file_patterns)
    if unacceptable_files:
        print(
            f"Found copies of unacceptable files in external wheel '{wheel.name}'",
            f'(matching {invalid_file_patterns}): ',
            unacceptable_files,
        )
        sys.exit(1)


def rpath_entries_inside_wheel(rpath: str, elf_dir: Path, wheel_root: Path) -> list[str]:
    """Return the entries of `rpath` that resolve to a directory inside the wheel.

    Only `$ORIGIN`-relative entries qualify. Absolute entries point at the build host, and the loader resolves
    anything else, such as `$$ORIGIN` or an empty entry, relative to the working directory.
    """
    kept = []
    for entry in rpath.split(':'):
        match = ORIGIN_RPATH_ENTRY.fullmatch(entry)
        if match and Path(os.path.normpath(f'{elf_dir}{match["subdir"] or ""}')).is_relative_to(wheel_root):
            kept.append(entry)
    return kept


def remove_rpaths_outside_wheel(wheel: Path, patcher) -> dict[str, tuple[str, str]]:
    """Rewrite `wheel` in place so that the RPATH of every ELF file only points inside the wheel.

    auditwheel already drops other entries from the files it patches, but leaves untouched the files that link
    no library it bundles. Returns the old and new RPATH of every file that changed, keyed by its path in the wheel.
    """
    from auditwheel.elfutils import elf_file_filter
    from auditwheel.wheeltools import InWheelCtx

    wheel = wheel.resolve()
    changed: dict[str, tuple[str, str]] = {}
    with InWheelCtx(str(wheel)) as ctx:
        wheel_root = Path(ctx.path)
        for name, _ in elf_file_filter(ctx.iter_files()):
            path = wheel_root / name
            rpath = patcher.get_rpath(str(path))
            if not rpath:
                continue

            kept = ':'.join(rpath_entries_inside_wheel(rpath, path.parent, wheel_root))
            if kept == rpath:
                continue

            if kept:
                patcher.set_rpath(str(path), kept)
            else:
                subprocess.check_call(['patchelf', '--remove-rpath', str(path)])
            changed[name] = (rpath, kept)

        if changed:
            ctx.out_wheel = str(wheel)

    return changed


def repair_linux(source_built_dir: str, source_external_dir: str, built_dir: str, external_dir: str) -> None:
    from auditwheel.patcher import Patchelf
    from auditwheel.policy import WheelPolicies
    from auditwheel.repair import repair_wheel
    from auditwheel.wheel_abi import NonPlatformWheel

    exclusions = frozenset(
        {
            # pymqi
            'libmqic_r.so',
        }
    )

    external_invalid_file_patterns = [
        # We don't accept OpenSSL in external wheels
        '*.libs/libssl*.so.3',
        '*.libs/libcrypto*.so.3',
    ]

    # Hardcoded policy to the minimum we need to currently support
    policies = WheelPolicies()
    policy = policies.get_policy_by_name(os.environ['MANYLINUX_POLICY'])
    abis = [policy['name'], *policy['aliases']]
    # We edit the policy to remove zlib out of the whitelist to match the whitelisting policy we use
    # on the Omnibus health check in the Agent
    policy['lib_whitelist'].remove('libz.so.1')
    del policy['symbol_versions']['ZLIB']

    for wheel in iter_wheels(source_external_dir):
        print(f'--> {wheel.name}')
        print('Using existing wheel')

        check_unacceptable_files(
            wheel,
            invalid_file_patterns=external_invalid_file_patterns,
        )
        shutil.move(wheel, external_dir)
        continue

    patcher = Patchelf()
    for wheel in iter_wheels(source_built_dir):
        print(f'--> {wheel.name}')
        try:
            repaired_wheel = repair_wheel(
                policies,
                str(wheel),
                abis=abis,
                lib_sdir='.libs',
                out_dir=built_dir,
                update_tags=True,
                patcher=patcher,
                exclude=exclusions,
            )
        except NonPlatformWheel:
            print('Using non-platform wheel without repair')
            # Platform independent wheels: move and rename to make platform specific
            new_name = str(WheelName.parse(wheel.name)._replace(platform_tag=os.environ['MANYLINUX_POLICY']))
            shutil.move(wheel, Path(built_dir) / new_name)
            continue
        else:
            print('Repaired wheel')

        if repaired_wheel is not None:
            for name, (old_rpath, new_rpath) in remove_rpaths_outside_wheel(Path(repaired_wheel), patcher).items():
                print(f'Removed RPATH entries outside the wheel from {name}: {old_rpath!r} -> {new_rpath!r}')


def repair_windows(source_built_dir: str, source_external_dir: str, built_dir: str, external_dir: str) -> None:
    exclusions = ['mqic.dll']

    external_invalid_file_patterns = [
        # We don't accept OpenSSL in external wheels
        '*.libs/libssl-3*.dll',
        '*.libs/libcrypto-3*.dll',
    ]

    for wheel in iter_wheels(source_external_dir):
        print(f'--> {wheel.name}')
        print('Using existing wheel')

        check_unacceptable_files(
            wheel,
            invalid_file_patterns=external_invalid_file_patterns,
        )
        shutil.move(wheel, external_dir)

    for wheel in iter_wheels(source_built_dir):
        print(f'--> {wheel.name}')
        # Platform independent wheels: move and rename to make platform specific
        wheel_name = WheelName.parse(wheel.name)
        if wheel_name.platform_tag == 'any':
            dest = str(wheel_name._replace(platform_tag='win_amd64'))
            shutil.move(wheel, Path(built_dir) / dest)
            continue

        process = subprocess.run(
            [
                sys.executable,
                '-m',
                'delvewheel',
                'repair',
                wheel,
                '--wheel-dir',
                built_dir,
                '--no-dll',
                os.pathsep.join(exclusions),
                '--no-diagnostic',
            ]
        )
        if process.returncode:
            print('Repairing failed')
            sys.exit(process.returncode)


def repair_darwin(source_built_dir: str, source_external_dir: str, built_dir: str, external_dir: str) -> None:
    from delocate import delocate_wheel
    from packaging.version import Version

    exclusions = [
        re.compile(s)
        for s in [
            # pymqi
            r'pymqe\.cpython-\d+-darwin\.so',
            # confluent_kafka
            # We leave cyrus-sasl out of the wheel because of the complexity involved in bundling it portably.
            # This means the confluent-kafka wheel will have a runtime dependency on this library
            r'libsasl2.\d\.dylib',
            # Whitelisted libraries based on the health check default whitelist that we have on omnibus:
            # https://github.com/DataDog/omnibus-ruby/blob/044a81fa1b0f1c50fc7083cb45e7d8f90d96905b/lib/omnibus/health_check.rb#L133-L152
            # We use that instead of the more relaxed policy that delocate_wheel defaults to.
            r'libobjc\.A\.dylib',
            r'libSystem\.B\.dylib',
            # Symlink of the previous one
            r'libgcc_s\.1\.dylib',
            r'CoreFoundation',
            r'CoreServices',
            r'Tcl$',
            r'Cocoa$',
            r'Carbon$',
            r'IOKit$',
            r'Kerberos',
            r'Tk$',
            r'libutil\.dylib',
            r'libffi\.dylib',
            r'libncurses\.5\.4\.dylib',
            r'libiconv',
            r'libstdc\+\+\.6\.dylib',
            r'libc\+\+\.1\.dylib',
            r'^/System/Library/',
        ]
    ]

    def copy_filt_func(libname):
        return not any(excl.search(libname) for excl in exclusions)

    min_macos_version = Version(os.environ["MACOSX_DEPLOYMENT_TARGET"])
    macos_target = (min_macos_version.major, min_macos_version.minor)
    arch = os.uname().machine

    for wheel in iter_wheels(source_external_dir):
        print(f'--> {wheel.name}')
        wheel_name = WheelName.parse(wheel.name)
        if wheel_name.name == 'ddtrace' and find_patterns_in_wheel(wheel, [MACOS_DDTRACE_LIBDDWAF_PATTERN]):
            shutil.move(wheel, Path(source_built_dir) / wheel.name)
            continue
        # build_wheels.py already swapped incompatible wheels for compatible ones of the same release where one
        # exists. Built wheels get this check from delocate below; external wheels only get it here.
        if not wheel_supports_macos(wheel.name, macos_target, arch):
            raise RuntimeError(
                f'External wheel {wheel.name} does not support macOS {min_macos_version} on {arch} and no wheel '
                'of the same release that does could be downloaded; build it from source by adding it to '
                '`always_build` in images/macos/extra_build.sh'
            )
        print('Using existing wheel')
        shutil.move(wheel, external_dir)

    for wheel in iter_wheels(source_built_dir):
        print(f'--> {wheel.name}')
        # Platform independent wheels: move and rename to make platform specific
        wheel_name = WheelName.parse(wheel.name)
        if wheel_name.platform_tag == 'any':
            dest = str(
                wheel_name._replace(
                    platform_tag=f'macosx_{min_macos_version.major}_{min_macos_version.minor}_universal2'
                )
            )
            shutil.move(wheel, Path(built_dir) / dest)
            continue

        # Platform dependent wheels: prune excluded files, verify target architecture & macOS version
        removed_libddwaf = _strip_macos_ddtrace_libddwaf(wheel)
        if removed_libddwaf:
            print('Removed bundled libddwaf from Agent ddtrace wheel:')
            print('\n'.join(removed_libddwaf))

            # Verify on the stripped input rather than delocate's output: delocate renames the
            # output wheel to match the macOS version it scans off the binaries, so its final
            # name is not known here. It only ever copies libraries in, so an input that is
            # clean of libddwaf guarantees the output is too.
            remaining_libddwaf = find_patterns_in_wheel(wheel, [MACOS_DDTRACE_LIBDDWAF_PATTERN])
            stale_record_entries = _find_record_references(wheel, MACOS_DDTRACE_LIBDDWAF_PATTERN)
            if remaining_libddwaf or stale_record_entries:
                raise RuntimeError(f'Failed to remove bundled libddwaf from {wheel.name}')

        copied_libs = delocate_wheel(
            str(wheel),
            str(Path(built_dir) / wheel.name),
            copy_filt_func=copy_filt_func,
            require_archs=[os.uname().machine],
            require_target_macos_version=min_macos_version,
        )
        print('Repaired wheel')
        if copied_libs:
            print('Libraries copied into the wheel:')
            print('\n'.join(copied_libs))
        else:
            print('No libraries were copied into the wheel.')


REPAIR_FUNCTIONS = {
    'linux': repair_linux,
    'win32': repair_windows,
    'darwin': repair_darwin,
}


def main():
    if sys.platform not in REPAIR_FUNCTIONS:
        print(f'Repair not implemented for platform: {sys.platform}')
        sys.exit(1)

    argparser = argparse.ArgumentParser(
        description='Repair wheels found in a directory with the platform-specific tool'
    )
    argparser.add_argument('--source-built-dir', required=True)
    argparser.add_argument('--source-external-dir', required=True)
    argparser.add_argument('--built-dir', required=True)
    argparser.add_argument('--external-dir', required=True)
    args = argparser.parse_args()

    print(f'Repairing wheels in: {args.source_built_dir}')
    print(f'Outputting built wheels to: {args.built_dir}')
    print(f'Outputting external wheels to: {args.external_dir}')
    REPAIR_FUNCTIONS[sys.platform](args.source_built_dir, args.source_external_dir, args.built_dir, args.external_dir)


if __name__ == '__main__':
    main()
