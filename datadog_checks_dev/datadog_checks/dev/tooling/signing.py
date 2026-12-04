# (C) Datadog, Inc. 2018-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
# ruff: noqa
import hashlib
import json
import os
import shutil

from cryptography.hazmat.primitives.serialization import load_pem_private_key
from in_toto import runlib
from in_toto.models._signer import GPGSignature, GPGSigner
from securesystemslib._gpg import functions as gpg_functions
from securesystemslib.formats import encode_canonical
from securesystemslib.signer import CryptoSigner, SSlibKey

from .constants import get_root
from .git import ignored_by_git, tracked_by_git
from ..subprocess import run_command
from ..fs import chdir, ensure_dir_exists, file_exists, path_join, stream_file_lines

LINK_DIR = '.in-toto'
STEP_NAME = 'tag'

# How long ddev will wait for GPG to finish, especially when asking dev for signature.
GPG_TIMEOUT_SECONDS = 60


class YubikeyException(Exception):
    pass


class NeitherTrackedNorIgnoredFileException(Exception):
    def __init__(self, filename):
        self.filename = filename

    def __str__(self):
        return f'{self.filename} has neither been tracked nor ignored by git and in-toto!'


class UntrackedButIgnoredFileException(Exception):
    def __init__(self, filename):
        self.filename = filename

    def __str__(self):
        return f'{self.filename} has not been tracked, but it should be ignored by git and in-toto!'


def read_gitignore_patterns():
    exclude_patterns = []

    for line in stream_file_lines('.gitignore'):
        line = line.strip()
        if line and not line.startswith('#'):
            exclude_patterns.append(line)

    return exclude_patterns


def get_key_id(gpg_exe):
    result = run_command(f'{gpg_exe} --card-status', capture='out', check=True)
    lines = result.stdout.splitlines()
    for line in lines:
        if line.startswith('Signature key ....:'):
            return line.split(':')[1].replace(' ', '')
    else:
        raise YubikeyException('Could not find private signing key on Yubikey!')


def gpg_command():
    return os.environ.get('GNUPG') or ('gpg2' if shutil.which('gpg2') else 'gpg')


class TimeoutGPGSigner(GPGSigner):
    """GPGSigner that waits longer for GPG, since securesystemslib 1.x no longer lets callers configure the timeout."""

    def sign(self, payload):
        return GPGSignature(
            **gpg_functions.create_signature(payload, self.keyid, self.homedir, timeout=GPG_TIMEOUT_SECONDS)
        )


def legacy_keyid(key):
    """Compute the keyid that securesystemslib < 1.0 assigned to this public key.

    The in-toto root layout lists keys by these keyids, so links must be signed with them to be verifiable.
    """
    key_meta = {
        'keytype': key.keytype,
        'scheme': key.scheme,
        'keyid_hash_algorithms': ['sha256', 'sha512'],
        'keyval': {'public': key.keyval['public'].rstrip('\n')},
    }
    return hashlib.sha256(encode_canonical(key_meta).encode('utf-8')).hexdigest()


def load_rsa_signer(path, password=None):
    with open(path, 'rb') as f:
        private_key = load_pem_private_key(f.read(), password.encode('utf-8') if password else None)

    public_key = SSlibKey.from_crypto(private_key.public_key())
    public_key.keyid = legacy_keyid(public_key)
    return CryptoSigner(private_key, public_key)


def run_in_toto(products, **kwargs):
    exclude_patterns = read_gitignore_patterns()

    runlib.in_toto_run(
        # Do not record files matching these patterns.
        exclude_patterns=exclude_patterns,
        # Do not execute any other command.
        link_cmd_args=[],
        # Do not record anything as input.
        material_list=None,
        # Use this step name.
        name=STEP_NAME,
        # Record every source file, except for exclude_patterns, as output.
        product_list=products,
        # Keep file size down
        compact_json=True,
        # Extra options
        **kwargs,
    )


def update_link_metadata(checks, core_workflow=True):
    root = get_root()
    ensure_dir_exists(path_join(root, LINK_DIR))

    # Sign only what affects each wheel
    products = []
    for check in checks:
        products.append(path_join(check, 'datadog_checks'))

        setup_file = path_join(check, 'setup.py')
        if file_exists(setup_file):
            products.append(setup_file)

        project_file = path_join(check, 'pyproject.toml')
        if file_exists(project_file):
            products.append(project_file)

        dep_file = path_join(check, 'requirements.in')
        if file_exists(dep_file):
            products.append(dep_file)

    if core_workflow:
        key_id = get_key_id(gpg_command())

        # Find this latest signed link metadata file on disk.
        # NOTE: in-toto currently uses the first 8 characters of the signing keyId.
        key_id_prefix = key_id[:8].lower()

        tag_link = f'{STEP_NAME}.{key_id_prefix}.link'
        # Normalize line endings, particularly on Windows, to deal with git.
        options = {'signer': TimeoutGPGSigner(keyid=key_id), 'normalize_line_endings': True}
    else:
        signing_key_path = os.getenv('IN_TOTO_SIGNING_KEY_PATH', '')
        signer = load_rsa_signer(signing_key_path, os.getenv('IN_TOTO_SIGNING_KEY_PASSWORD'))

        # NOTE: in-toto currently uses the first 8 characters of the signing keyID,
        # the latter of which we assume is the key filename.
        key_id_prefix = signer.public_key.keyid[:8].lower()

        tag_link = f'{STEP_NAME}.{key_id_prefix}.link'
        # Do not allow machine to normalize line endings, because it is not on Windows,
        # for which git might rewrite line endings in files.
        options = {'signer': signer, 'normalize_line_endings': False}

    # Final location of metadata file.
    metadata_file = path_join(LINK_DIR, tag_link)

    with chdir(root):
        # We should ignore products untracked and ignored by git.
        run_in_toto(products, **options)

        # Check whether each signed product is being tracked AND ignored by git.
        # NOTE: We have to check now *AFTER* signing the tag link file, so that
        # we can check against the actual complete list of products.
        with open(tag_link) as tag_json:
            tag = json.load(tag_json)
            products = tag['signed']['products']

        for product in products:
            # If NOT tracked...
            if not tracked_by_git(product):
                # First, delete the tag link off disk so as not to pollute.
                os.remove(tag_link)

                # AND NOT ignored, then it most likely means the developer
                # forgot to add the file to git.
                if not ignored_by_git(product):
                    raise NeitherTrackedNorIgnoredFileException(product)
                # AND ignored, then it most likely means that incorrectly
                # recorded with in-toto files ignored by git.
                else:
                    raise UntrackedButIgnoredFileException(product)

        # Move it to the expected location.
        shutil.move(tag_link, metadata_file)

    return (metadata_file,)
