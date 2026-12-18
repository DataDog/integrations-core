# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Send Active Directory user and computer records as generic resources.

Only the domain controller holding the PDC emulator role collects, so each domain is read once.
Every crawl is a full snapshot: change detection happens downstream, and records expire after
`EXPIRY_INTERVALS` missed crawls, which is how deleted objects drop out.
"""

import math
import re
import struct
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from typing import Protocol

from datadog_checks.base import AgentCheck
from datadog_checks.base.utils.genresources import INCLUDE_ALL

try:
    import datadog_agent
except ImportError:
    from datadog_checks.base.stubs import datadog_agent

DEFAULT_CRAWL_INTERVAL = 3600
# The Agent's default for `genresources.input_chan_size`.
DEFAULT_INPUT_CHAN_SIZE = 100
MIN_CRAWL_INTERVAL = 1800
EXPIRY_INTERVALS = 3
PAGE_SIZE = 1000

USER_TYPE = 'active_directory_user'
COMPUTER_TYPE = 'active_directory_computer'

# People, plus group managed and standalone managed service accounts, which are non-human identities
# whose objectCategory is not `person`.
USER_FILTER = (
    '(|(&(objectCategory=person)(objectClass=user))'
    '(objectClass=msDS-GroupManagedServiceAccount)(objectClass=msDS-ManagedServiceAccount))'
)
MANAGED_SERVICE_ACCOUNT_CLASSES = {'msds-groupmanagedserviceaccount', 'msds-managedserviceaccount'}
COMPUTER_FILTER = '(objectCategory=computer)'

# Explicit allow-list of attributes read from the directory. Secrets and non-replicated values
# (`lastLogon`, `badPwdCount`) are deliberately absent.
USER_ATTRIBUTES = [
    'objectGUID',
    'objectSid',
    'objectClass',
    'primaryGroupID',
    'sAMAccountName',
    'userPrincipalName',
    'mail',
    'employeeID',
    'givenName',
    'sn',
    'displayName',
    'physicalDeliveryOfficeName',
    'distinguishedName',
    'userAccountControl',
    # Computed on request, so it is only returned when listed explicitly.
    'msDS-User-Account-Control-Computed',
    'accountExpires',
    'whenCreated',
    'lastLogonTimestamp',
    'pwdLastSet',
    'memberOf',
    'adminCount',
    'servicePrincipalName',
    'department',
    'title',
    'manager',
]
COMPUTER_ATTRIBUTES = [
    'objectGUID',
    'objectSid',
    'sAMAccountName',
    'name',
    'distinguishedName',
    'dNSHostName',
    'userAccountControl',
    'whenCreated',
    'operatingSystem',
    'operatingSystemVersion',
    'lastLogonTimestamp',
    'msDS-AllowedToDelegateTo',
]

# https://learn.microsoft.com/en-us/troubleshoot/windows-server/active-directory/useraccountcontrol-manipulate-account-properties
UAC_ACCOUNTDISABLE = 0x2
UAC_PASSWD_NOTREQD = 0x20
UAC_DONT_EXPIRE_PASSWORD = 0x10000
UAC_TRUSTED_FOR_DELEGATION = 0x80000
UAC_DONT_REQ_PREAUTH = 0x400000
UAC_SERVER_TRUST_ACCOUNT = 0x2000  # domain controller
UAC_PARTIAL_SECRETS_ACCOUNT = 0x4000000  # read-only domain controller
# Bit of msDS-User-Account-Control-Computed: lockoutTime stays set after a lockout expires, this does not.
UAC_COMPUTED_LOCKOUT = 0x10

# Well-known privileged groups, identified by SID because group names are localized.
# Domain Admins, Schema Admins, Enterprise Admins, Key Admins, Enterprise Key Admins (relative to the domain SID).
PRIVILEGED_DOMAIN_RIDS = (512, 518, 519, 526, 527)
# Schema Admins, Enterprise Admins and Enterprise Key Admins exist only in the forest root, as universal groups;
# child domains read them from the Global Catalog.
FOREST_ROOT_RIDS = (518, 519, 527)
# Administrators, Account Operators, Server Operators, Print Operators, Backup Operators.
PRIVILEGED_BUILTIN_SIDS = ('S-1-5-32-544', 'S-1-5-32-548', 'S-1-5-32-549', 'S-1-5-32-550', 'S-1-5-32-551')

# LDAP_MATCHING_RULE_IN_CHAIN: the server resolves nested group membership.
IN_CHAIN_RULE = '1.2.840.113556.1.4.1941'
# A DC drops the connection on a request past its MaxReceiveBuffer, 10 MB by default; this stays well below it.
# https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-adts/3f0137a1-63df-400c-bf97-e1040f055a99
MAX_FILTER_BYTES = 256 * 1024

# FILETIME values AD uses to mean "never".
FILETIME_NEVER = (0, 0x7FFFFFFFFFFFFFFF)
FILETIME_EPOCH_OFFSET = 116444736000000000  # 100ns intervals between 1601-01-01 and 1970-01-01

# A directory entry: attribute name to its values.
Entry = dict[str, list]


class Directory(Protocol):
    def read_root_dse(self, attribute: str) -> str: ...

    def read_object(self, dn: str, attributes: list[str], global_catalog: bool = False) -> Entry: ...

    def search(
        self, base_dn: str, ldap_filter: str, attributes: list[str], global_catalog: bool = False
    ) -> Iterator[Entry]: ...


def guid_to_str(value: bytes) -> str:
    return str(uuid.UUID(bytes_le=value))


def sid_to_str(value: bytes) -> str:
    revision, count = value[0], value[1]
    authority = int.from_bytes(value[2:8], 'big')
    sub_authorities = struct.unpack(f'<{count}I', value[8 : 8 + 4 * count])
    return '-'.join(['S', str(revision), str(authority), *map(str, sub_authorities)])


def sid_to_bytes(value: str) -> bytes:
    _, revision, authority, *sub_authorities = value.split('-')
    return (
        bytes([int(revision), len(sub_authorities)])
        + int(authority).to_bytes(6, 'big')
        + struct.pack(f'<{len(sub_authorities)}I', *map(int, sub_authorities))
    )


def filetime_to_iso(value: int | None) -> str | None:
    if value is None or value in FILETIME_NEVER:
        return None
    seconds = (value - FILETIME_EPOCH_OFFSET) // 10_000_000
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    except (ValueError, OverflowError, OSError):
        # Dates that tools can set but Python can't represent, such as past year 9999.
        return None


def datetime_to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _dn_components(dn: str) -> list[tuple[str, str]]:
    components = []
    for rdn in re.findall(r'(?:\\.|[^,])+', dn):
        attribute, _, value = rdn.partition('=')
        components.append((attribute.strip().upper(), re.sub(r'\\(.)', r'\1', value)))
    return components


def domain_from_dn(dn: str) -> str:
    return '.'.join(value for attribute, value in _dn_components(dn) if attribute == 'DC')


def ou_path_from_dn(dn: str) -> str:
    """Return the object's containers from the domain root down, e.g. `Users/Engineering`."""
    parents = [value for attribute, value in _dn_components(dn)[1:] if attribute != 'DC']
    return '/'.join(reversed(parents))


def escape_filter_value(value: str) -> str:
    """Escape a value for use in an LDAP filter (RFC 4515)."""
    return ''.join(f'\\{ord(c):02x}' if c in '\\*()\0' else c for c in value)


def _escape_bytes(value: bytes) -> str:
    return ''.join(f'\\{b:02x}' for b in value)


def _groups_by_sid_filter(sids: list[str]) -> str:
    clauses = ''.join(f'(objectSid={_escape_bytes(sid_to_bytes(sid))})' for sid in sids)
    return f'(&(objectCategory=group)(|{clauses}))'


def privileged_group_filter(domain_sid: str) -> str:
    return _groups_by_sid_filter(
        [f'{domain_sid}-{rid}' for rid in PRIVILEGED_DOMAIN_RIDS] + list(PRIVILEGED_BUILTIN_SIDS)
    )


def forest_root_group_filter(root_sid: str) -> str:
    return _groups_by_sid_filter([f'{root_sid}-{rid}' for rid in FOREST_ROOT_RIDS])


def nested_members_filter(group_dn: str) -> str:
    return f'(&{USER_FILTER}(memberOf:{IN_CHAIN_RULE}:={escape_filter_value(group_dn)}))'


def nested_groups_filter(*group_dns: str) -> str:
    """Match groups nested at any depth in any of `group_dns`."""
    clauses = ''.join(f'(memberOf:{IN_CHAIN_RULE}:={escape_filter_value(dn)})' for dn in group_dns)
    if len(group_dns) > 1:
        clauses = f'(|{clauses})'
    return f'(&(objectCategory=group){clauses})'


def nested_groups_filters(group_dns: list[str]) -> Iterator[str]:
    """Split `nested_groups_filter` over `group_dns` into filters that each encode to at most `MAX_FILTER_BYTES`."""
    overhead = len('(&(objectCategory=group)(|))')
    batch, size = [], overhead
    for dn in group_dns:
        clause = len(f'(memberOf:{IN_CHAIN_RULE}:={escape_filter_value(dn)})'.encode())
        if batch and size + clause > MAX_FILTER_BYTES:
            yield nested_groups_filter(*batch)
            batch, size = [], overhead
        batch.append(dn)
        size += clause
    if batch:
        yield nested_groups_filter(*batch)


def crossref_filter(domain_dn: str) -> str:
    """Match the domain's entry under `CN=Partitions`, which holds its NetBIOS name."""
    return f'(&(objectClass=crossRef)(nCName={escape_filter_value(domain_dn)}))'


def column_values(values: list[tuple[object, int]]) -> list:
    """Unwrap ADSI `(value, type)` pairs, converting binary buffers to bytes."""
    return [bytes(value) if isinstance(value, memoryview) else value for value, _ in values]


def _first(entry: Entry, attribute: str) -> object:
    values = entry.get(attribute)
    return values[0] if values else None


def build_user_record(
    entry: Entry,
    guid_by_dn: dict[str, str],
    privileged_groups: dict[str, set[str]],
    domain_netbios_name: str | None = None,
    privileged_by_primary_rid: dict[int, set[str]] | None = None,
    privileged_by_group_dn: dict[str, set[str]] | None = None,
    domain_sid: str | None = None,
) -> dict:
    dn = _first(entry, 'distinguishedName')
    user_id = guid_to_str(_first(entry, 'objectGUID'))
    primary_groups = (privileged_by_primary_rid or {}).get(_first(entry, 'primaryGroupID'), set())
    by_dn = privileged_by_group_dn or {}
    member_of_groups = set().union(*(by_dn.get(group.lower(), ()) for group in entry.get('memberOf', [])))
    groups = sorted(privileged_groups.get(user_id, set()) | primary_groups | member_of_groups)
    manager = _first(entry, 'manager')
    uac = _first(entry, 'userAccountControl')
    object_classes = {value.lower() for value in entry.get('objectClass', [])}
    return {
        'id': user_id,
        'sid': sid_to_str(_first(entry, 'objectSid')),
        'account_name': _first(entry, 'sAMAccountName'),
        'user_principal_name': _first(entry, 'userPrincipalName'),
        'email': _first(entry, 'mail'),
        'employee_id': _first(entry, 'employeeID'),
        'given_name': _first(entry, 'givenName'),
        'surname': _first(entry, 'sn'),
        'full_display_name': _first(entry, 'displayName'),
        'domain': domain_from_dn(dn),
        'domain_netbios_name': domain_netbios_name,
        'domain_sid': domain_sid,
        'ou_path': ou_path_from_dn(dn),
        'account': {
            'enabled': not uac & UAC_ACCOUNTDISABLE,
            'locked': bool((_first(entry, 'msDS-User-Account-Control-Computed') or 0) & UAC_COMPUTED_LOCKOUT),
            'expires_at': filetime_to_iso(_first(entry, 'accountExpires')),
            'password_never_expires': bool(uac & UAC_DONT_EXPIRE_PASSWORD),
            'password_not_required': bool(uac & UAC_PASSWD_NOTREQD),
            'preauth_not_required': bool(uac & UAC_DONT_REQ_PREAUTH),
        },
        'created_at': datetime_to_iso(_first(entry, 'whenCreated')),
        'last_logon_at': filetime_to_iso(_first(entry, 'lastLogonTimestamp')),
        'password_last_set_at': filetime_to_iso(_first(entry, 'pwdLastSet')),
        'groups': {'member_of': list(entry.get('memberOf', []))},
        # adminCount is reported separately: AD never clears it when an account leaves a protected group.
        'privilege': {
            'is_privileged': bool(groups),
            'privileged_groups': groups,
            'admin_count': _first(entry, 'adminCount') == 1,
        },
        'service_account': {
            'service_principal_names': list(entry.get('servicePrincipalName', [])),
            'managed': bool(object_classes & MANAGED_SERVICE_ACCOUNT_CLASSES),
        },
        'organization': {
            'department': _first(entry, 'department'),
            'title': _first(entry, 'title'),
            'office': _first(entry, 'physicalDeliveryOfficeName'),
            'manager_id': guid_by_dn.get(manager.lower()) if manager else None,
        },
    }


def build_computer_record(entry: Entry, domain_netbios_name: str | None = None, domain_sid: str | None = None) -> dict:
    dn = _first(entry, 'distinguishedName')
    uac = _first(entry, 'userAccountControl')
    if uac & UAC_SERVER_TRUST_ACCOUNT:
        role = 'domain_controller'
    elif uac & UAC_PARTIAL_SECRETS_ACCOUNT:
        role = 'read_only_domain_controller'
    else:
        role = 'member'
    return {
        'id': guid_to_str(_first(entry, 'objectGUID')),
        'sid': sid_to_str(_first(entry, 'objectSid')),
        # `NAME$`, as machine accounts appear in logon events.
        'account_name': _first(entry, 'sAMAccountName'),
        # Always set, unlike dNSHostName, which stays empty until a machine joins the domain.
        'computer_name': _first(entry, 'name'),
        'hostname': _first(entry, 'dNSHostName'),
        'domain': domain_from_dn(dn),
        'domain_netbios_name': domain_netbios_name,
        'domain_sid': domain_sid,
        'ou_path': ou_path_from_dn(dn),
        'role': role,
        'created_at': datetime_to_iso(_first(entry, 'whenCreated')),
        'enabled': not uac & UAC_ACCOUNTDISABLE,
        'os': {'name': _first(entry, 'operatingSystem'), 'version': _first(entry, 'operatingSystemVersion')},
        'last_logon_at': filetime_to_iso(_first(entry, 'lastLogonTimestamp')),
        'delegation': {
            'unconstrained': bool(uac & UAC_TRUSTED_FOR_DELEGATION),
            'allowed_targets': list(entry.get('msDS-AllowedToDelegateTo', [])),
        },
    }


class AdsiDirectory:
    """Reads the local domain controller through ADSI, authenticated as the Agent's own Windows account."""

    def __init__(self):
        import win32api
        import win32con

        self._server = win32api.GetComputerNameEx(win32con.ComputerNameDnsFullyQualified)

    def read_root_dse(self, attribute: str) -> str:
        from win32com import adsi

        return adsi.ADsGetObject(f'LDAP://{self._server}/RootDSE').Get(attribute)

    def read_object(self, dn: str, attributes: list[str], global_catalog: bool = False) -> Entry:
        from win32com.adsi import adsicon

        return next(self._search(dn, '(objectClass=*)', attributes, adsicon.ADS_SCOPE_BASE, global_catalog), {})

    def search(
        self, base_dn: str, ldap_filter: str, attributes: list[str], global_catalog: bool = False
    ) -> Iterator[Entry]:
        from win32com.adsi import adsicon

        return self._search(base_dn, ldap_filter, attributes, adsicon.ADS_SCOPE_SUBTREE, global_catalog)

    def _search(
        self, base_dn: str, ldap_filter: str, attributes: list[str], scope: int, global_catalog: bool = False
    ) -> Iterator[Entry]:
        from win32com import adsi
        from win32com.adsi import adsicon

        path = base_dn.replace('/', '\\/')  # `/` separates the server from the DN in an ADsPath
        # The local domain controller may not be a Global Catalog; serverless binding locates one in this forest.
        adspath = f'GC://{path}' if global_catalog else f'LDAP://{self._server}/{path}'
        searcher = adsi.ADsGetObject(adspath, adsi.IID_IDirectorySearch)
        searcher.SetSearchPreference(
            [
                (adsicon.ADS_SEARCHPREF_SEARCH_SCOPE, (scope,)),
                (adsicon.ADS_SEARCHPREF_PAGESIZE, (PAGE_SIZE,)),
                # Child domains have their own PDC emulator; never follow referrals into them.
                (adsicon.ADS_SEARCHPREF_CHASE_REFERRALS, (adsicon.ADS_CHASE_REFERRALS_NEVER,)),
            ]
        )
        # Requested names may carry a range (`memberOf;range=1500-*`); results are keyed by the bare name.
        requested = {name.split(';', 1)[0].lower(): name.split(';', 1)[0] for name in attributes}
        handle = searcher.ExecuteSearch(ldap_filter, attributes)
        try:
            while searcher.GetNextRow(handle) != adsicon.S_ADS_NOMORE_ROWS:
                entry = {}
                next_range = {}
                # Walk the returned columns: past AD's per-attribute value limit a column is named
                # `memberOf;range=0-1499` instead of `memberOf`, and the rest must be read separately.
                while (column := searcher.GetNextColumnName(handle)) is not None:
                    name, _, value_range = column.partition(';range=')
                    attribute = requested.get(name.lower())
                    if attribute is None:
                        continue
                    _, _, values = searcher.GetColumn(handle, column)
                    entry.setdefault(attribute, []).extend(column_values(values))
                    if value_range and not value_range.endswith('*'):
                        next_range[attribute] = int(value_range.rsplit('-', 1)[1]) + 1
                # A follow-up read is a base search on the object, so its DN is known even when the response omits
                # it. A subtree row without a readable DN can't be read further. The partial entry is still yielded:
                # the record builders reject entries without a DN, so its partial values are never sent.
                dn = _first(entry, 'distinguishedName')
                if not dn and scope == adsicon.ADS_SCOPE_BASE:
                    dn = base_dn
                for attribute, start in next_range.items() if dn else ():
                    # Also read the DN, so a follow-up that is itself partial can read the next range.
                    rest = self.read_object(dn, ['distinguishedName', f'{attribute};range={start}-*'], global_catalog)
                    entry[attribute].extend(rest.get(attribute, []))
                yield entry
        finally:
            searcher.CloseSearchHandle(handle)


def resolve_interval(configured: float | None) -> tuple[int, int | None]:
    """Return the real crawl period, and the minimum gap the check enforces between crawls.

    - Not set: the Agent runs the check every 15s, so the check gates crawls to one per hour.
    - Below the minimum: the Agent still runs at the configured interval and the check skips runs until the
      minimum has passed, so crawls land on the first scheduled run at or after it.
    - Otherwise: the Agent already schedules one run per interval. No gate is added, since it would skip runs
      that start a little early.
    """
    if not configured:
        return DEFAULT_CRAWL_INTERVAL, DEFAULT_CRAWL_INTERVAL
    configured = max(1, int(configured))  # sub-second values would truncate to 0
    if configured < MIN_CRAWL_INTERVAL:
        return math.ceil(MIN_CRAWL_INTERVAL / configured) * configured, MIN_CRAWL_INTERVAL
    return configured, None


class ActiveDirectoryDirectoryCheck(AgentCheck):
    __NAMESPACE__ = 'active_directory'

    def __init__(self, name: str, init_config: dict, instances: list[dict]):
        super().__init__(name, init_config, instances)
        configured = self.instance.get('min_collection_interval')
        self._interval, self._min_gap = resolve_interval(configured)
        if configured and self._min_gap == MIN_CRAWL_INTERVAL:
            # Every crawl reads the whole directory from the PDC emulator.
            self.log.warning(
                'min_collection_interval %s is below the minimum of %s seconds for directory collection; '
                'crawling every %s seconds',
                configured,
                MIN_CRAWL_INTERVAL,
                self._interval,
            )
        self._tags = list(self.instance.get('tags') or [])
        self._last_crawl: int | None = None
        self._last_error: str | None = None
        self._crawl_warnings: list[str] = []
        self._crawl_metrics: list[tuple[str, int, list[str]]] = []
        self._directory: Directory | None = None

    def check(self, _: dict) -> None:
        now = int(time.time())
        if self._min_gap and self._last_crawl is not None and now - self._last_crawl < self._min_gap:
            # `agent status` shows only the last run, so the last crawl's results are reported until the next one.
            # The warnings were logged once when the crawl ran, so they are only added to `agent status` here.
            self.warnings.extend(self._crawl_warnings)
            for name, value, tags in self._crawl_metrics:
                self.gauge(name, value, tags=tags)
            if self._last_error:
                raise Exception(f'Last directory crawl failed: {self._last_error}')
            return
        # Set before crawling so a failing crawl is retried next interval, not on every run.
        self._last_crawl = now
        self._last_error = None
        self._crawl_warnings = []
        self._crawl_metrics = []

        if self._directory is None:
            self._directory = AdsiDirectory()

        import pythoncom

        # The Agent runs checks on varying worker threads, and ADSI needs COM initialized on the
        # calling thread; without it ADsGetObject fails with MK_E_SYNTAX ("Invalid syntax").
        pythoncom.CoInitialize()
        try:
            self._crawl(self._directory, now)
        except Exception as e:
            self._last_error = str(e)
            raise
        finally:
            pythoncom.CoUninitialize()

    def _crawl(self, directory: Directory, now: int) -> None:
        domain_dn = directory.read_root_dse('defaultNamingContext')
        server = directory.read_root_dse('dsServiceName')
        domain = directory.read_object(domain_dn, ['fSMORoleOwner', 'objectSid'])
        pdc = _first(domain, 'fSMORoleOwner')
        if not pdc:
            # Every DC would skip collection, so this must not look like the normal non-PDC case.
            self._crawl_warning(f'Cannot read fSMORoleOwner on {domain_dn}; directory collection is skipped')
        is_pdc = bool(pdc) and pdc.lower() == server.lower()
        # Each domain has its own PDC emulator, so the tag separates the domains of a forest.
        tags = self._tags + [f'domain:{domain_from_dn(domain_dn)}']
        self._crawl_gauge('directory.is_pdc_emulator', int(is_pdc), tags)
        if not is_pdc:
            self.log.debug('Skipping directory collection: this domain controller is not the PDC emulator')
            return

        expire_at = now + EXPIRY_INTERVALS * self._interval
        domain_sid = sid_to_str(_first(domain, 'objectSid'))
        config_dn = directory.read_root_dse('configurationNamingContext')
        crossref = next(directory.search(f'CN=Partitions,{config_dn}', crossref_filter(domain_dn), ['nETBIOSName']), {})
        netbios_name = _first(crossref, 'nETBIOSName')

        privileged_groups, privileged_by_primary_rid, privileged_by_group_dn = self._privileged_groups(
            directory, domain_dn, domain_sid
        )

        # A light first pass maps every user DN to its GUID, so managers resolve without holding full entries.
        guid_by_dn = {}
        for entry in directory.search(domain_dn, USER_FILTER, ['distinguishedName', 'objectGUID']):
            dn, object_guid = _first(entry, 'distinguishedName'), _first(entry, 'objectGUID')
            if dn and object_guid:  # Otherwise skipped when its record is built below.
                guid_by_dn[dn.lower()] = guid_to_str(object_guid)

        def build_user(entry: Entry) -> dict:
            return build_user_record(
                entry,
                guid_by_dn,
                privileged_groups,
                domain_netbios_name=netbios_name,
                privileged_by_primary_rid=privileged_by_primary_rid,
                privileged_by_group_dn=privileged_by_group_dn,
                domain_sid=domain_sid,
            )

        def build_computer(entry: Entry) -> dict:
            return build_computer_record(entry, domain_netbios_name=netbios_name, domain_sid=domain_sid)

        users = directory.search(domain_dn, USER_FILTER, USER_ATTRIBUTES)
        sent_users = self._submit_all(USER_TYPE, users, build_user, now, expire_at)
        computers = directory.search(domain_dn, COMPUTER_FILTER, COMPUTER_ATTRIBUTES)
        sent_computers = self._submit_all(COMPUTER_TYPE, computers, build_computer, now, expire_at)

        self._crawl_gauge('directory.records', sent_users, tags + [f'record_type:{USER_TYPE}'])
        self._crawl_gauge('directory.records', sent_computers, tags + [f'record_type:{COMPUTER_TYPE}'])

        # The Agent drops records that don't fit its genresources buffer, and the check can't see those drops.
        # The Agent never uses fewer slots than its default, whatever lower value is configured.
        chan_size = max(int(datadog_agent.get_config('genresources.input_chan_size') or 0), DEFAULT_INPUT_CHAN_SIZE)
        if (sent := sent_users + sent_computers) > chan_size:
            self._crawl_warning(
                f'Sent {sent} records, more than genresources.input_chan_size ({chan_size}); the Agent may drop '
                'some. Set genresources.input_chan_size in datadog.yaml above the number of users and computers.'
            )

    def _privileged_groups(
        self, directory: Directory, domain_dn: str, domain_sid: str
    ) -> tuple[defaultdict[str, set[str]], defaultdict[int, set[str]], defaultdict[str, set[str]]]:
        """Return the privileged groups of each user GUID, of each primary group RID, and of each group DN.

        This domain's privileged groups, and every group nested in them, are mapped by DN and matched against users'
        memberOf. Primary group memberships are absent from memberOf, so the same groups also map by RID and users are
        matched on primaryGroupID. Forest root groups are resolved to user GUIDs through the Global Catalog.
        """
        privileged_groups = defaultdict(set)
        privileged_by_primary_rid = defaultdict(set)
        privileged_by_group_dn = defaultdict(set)
        attributes = ['distinguishedName', 'sAMAccountName', 'objectSid']
        for group in directory.search(domain_dn, privileged_group_filter(domain_sid), attributes):
            self._add_group_members(
                directory,
                domain_dn,
                domain_sid,
                group,
                privileged_groups,
                privileged_by_primary_rid,
                privileged_by_group_dn,
            )

        root_dn = directory.read_root_dse('rootDomainNamingContext')
        if root_dn.lower() != domain_dn.lower():
            # Best effort: without a reachable Global Catalog the rest of the snapshot is still sent.
            try:
                root = directory.read_object(root_dn, ['objectSid'], global_catalog=True)
                root_groups = directory.search(
                    root_dn,
                    forest_root_group_filter(sid_to_str(_first(root, 'objectSid'))),
                    attributes,
                    global_catalog=True,
                )
                for group in root_groups:
                    self._add_group_members(
                        directory,
                        domain_dn,
                        domain_sid,
                        group,
                        privileged_groups,
                        privileged_by_primary_rid,
                        privileged_by_group_dn,
                        global_catalog=True,
                    )
            except Exception as e:
                self._crawl_warning(
                    'Cannot read the forest root privileged groups from the Global Catalog; members of Schema Admins '
                    f'and Enterprise Admins are not marked privileged: {e}'
                )
                self.log.debug('Global Catalog lookup failed', exc_info=True)
        return privileged_groups, privileged_by_primary_rid, privileged_by_group_dn

    def _add_group_members(
        self,
        directory: Directory,
        domain_dn: str,
        domain_sid: str,
        group: Entry,
        privileged_groups: defaultdict[str, set[str]],
        privileged_by_primary_rid: defaultdict[int, set[str]],
        privileged_by_group_dn: defaultdict[str, set[str]],
        global_catalog: bool = False,
    ) -> None:
        """Record how this domain's users reach a privileged group, directly or through nested groups."""
        group_dn = _first(group, 'distinguishedName')
        group_name = _first(group, 'sAMAccountName')
        if not group_dn or not group_name:
            self.log.warning('Cannot read privileged group %s; its members are not marked privileged', group_dn)
            return
        if global_catalog:
            # Universal group memberships are complete in every Global Catalog, and this domain's DC may not hold
            # them, so users reaching the root group through universal groups are found here. Read before the
            # nested-group search, so a failure there doesn't lose the direct members.
            self._add_chain_members(directory, domain_dn, group_dn, group_name, privileged_groups, global_catalog)
        nested = list(
            directory.search(
                domain_dn, nested_groups_filter(group_dn), ['distinguishedName', 'objectSid'], global_catalog
            )
        )
        if global_catalog:
            # A Global Catalog outside this domain holds no members of its global groups, so this domain's groups
            # nested in the root group are expanded on the local DC and matched against users' memberOf.
            local_groups = []
            for nested_group in nested:
                if not (sid := _first(nested_group, 'objectSid')):
                    self._warn_unreadable_sid(nested_group)
                    continue
                # The Global Catalog also returns groups of the domains below this one; they mean nothing here.
                if sid_to_str(sid).rsplit('-', 1)[0] == domain_sid:
                    local_groups.append(nested_group)
            # One search for all of them: the Global Catalog already returns every depth, so searches per group
            # would repeat the deeper groups. A group without a readable DN still counts for its RID.
            expand = list(dict.fromkeys(dn for g in local_groups if (dn := _first(g, 'distinguishedName'))))
            found = set(expand)
            for ldap_filter in nested_groups_filters(expand):
                # A failed batch only loses the groups it would have found, not those already collected.
                try:
                    for local_group in directory.search(domain_dn, ldap_filter, ['distinguishedName', 'objectSid']):
                        dn = _first(local_group, 'distinguishedName')
                        if dn not in found:
                            local_groups.append(local_group)
                        # Several batches can return the same deeper group; one without a DN still counts for its RID.
                        if dn:
                            found.add(dn)
                except Exception as e:
                    self._crawl_warning(
                        f'Cannot expand the groups nested in {group_name} on the local domain controller; members of '
                        f'some of them are not marked privileged: {e}'
                    )
                    self.log.debug('Local expansion failed', exc_info=True)
        else:
            local_groups = [group, *nested]
            if any(not _first(nested_group, 'distinguishedName') for nested_group in nested):
                # memberOf can't be matched to a nested group whose DN an ACL hides, so its members are found by
                # following the membership links instead. This costs a domain-wide search on every crawl while the
                # ACL stays. A group whose objectCategory is hidden isn't returned at all and is still missed.
                self.log.debug('A group nested in %s has no readable DN; searching its members in chain', group_name)
                self._add_chain_members(directory, domain_dn, group_dn, group_name, privileged_groups)
        # memberOf lists only direct groups, so the group and every group nested in it map to it.
        for local_group in local_groups:
            if dn := _first(local_group, 'distinguishedName'):
                privileged_by_group_dn[dn.lower()].add(group_name)
        # primaryGroupID holds only a RID of the user's own domain, so only this domain's groups map by RID.
        for local_group in local_groups:
            if not (sid := _first(local_group, 'objectSid')):
                self._warn_unreadable_sid(local_group)
                continue
            privileged_by_primary_rid[int(sid_to_str(sid).rsplit('-', 1)[1])].add(group_name)

    def _add_chain_members(
        self,
        directory: Directory,
        domain_dn: str,
        group_dn: str,
        group_name: str,
        privileged_groups: defaultdict[str, set[str]],
        global_catalog: bool = False,
    ) -> None:
        """Record this domain's users in `group_dn` at any depth, resolved by the server."""
        members = directory.search(domain_dn, nested_members_filter(group_dn), ['objectGUID'], global_catalog)
        for member in members:
            # A member without a readable GUID has no record either, so skipping it loses nothing.
            if object_guid := _first(member, 'objectGUID'):
                privileged_groups[guid_to_str(object_guid)].add(group_name)

    def _warn_unreadable_sid(self, group: Entry) -> None:
        self.log.warning(
            'Cannot read the SID of %s; its primary-group members are not marked privileged',
            _first(group, 'distinguishedName'),
        )

    def _crawl_gauge(self, name: str, value: int, tags: list[str]) -> None:
        self._crawl_metrics.append((name, value, tags))
        self.gauge(name, value, tags=tags)

    def _crawl_warning(self, message: str) -> None:
        self._crawl_warnings.append(message)
        self.warning(message)

    def _submit_all(
        self, record_type: str, entries: Iterable[Entry], build: Callable[[Entry], dict], seen_at: int, expire_at: int
    ) -> int:
        """Build and send each record, returning how many were submitted.

        An entry the Agent account can't fully read, for example because an ACL hides an attribute, is skipped so it
        doesn't stop the rest of the snapshot. ACLs persist between crawls, so skips are summarized in one warning.
        """
        sent = skipped = 0
        for entry in entries:
            try:
                record = build(entry)
            # The errors a missing or malformed attribute raises in the converters; anything else is a bug and fails.
            except (TypeError, ValueError, KeyError, IndexError, struct.error) as e:
                self.log.debug('Skipping %s %s: %s', record_type, _first(entry, 'distinguishedName'), e, exc_info=True)
                skipped += 1
                continue
            self.submit_generic_resource(
                type=record_type,
                key=record['id'],
                fields=record,
                include=INCLUDE_ALL,
                seen_at=seen_at,
                expire_at=expire_at,
            )
            sent += 1
        if skipped:
            self._crawl_warning(
                f'Skipped {skipped} {record_type} records the Agent account cannot fully read; '
                'enable debug logging to list them'
            )
        return sent
