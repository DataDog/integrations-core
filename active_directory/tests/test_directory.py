# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import json
import logging
import re
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone

import pytest
from win32com.adsi import adsicon

from datadog_checks.active_directory import ActiveDirectoryCheck
from datadog_checks.active_directory.directory import (
    COMPUTER_FILTER,
    USER_ATTRIBUTES,
    USER_FILTER,
    ActiveDirectoryDirectoryCheck,
    AdsiDirectory,
    Entry,
    build_computer_record,
    build_user_record,
    column_values,
    crossref_filter,
    domain_from_dn,
    escape_filter_value,
    filetime_to_iso,
    forest_root_group_filter,
    guid_to_str,
    nested_groups_filter,
    nested_groups_filters,
    nested_members_filter,
    ou_path_from_dn,
    privileged_group_filter,
    resolve_interval,
    sid_to_bytes,
    sid_to_str,
)
from datadog_checks.base.stubs.aggregator import AggregatorStub
from datadog_checks.base.utils.genresources import GenericResource, GenericResourceEvent
from datadog_checks.dev.utils import get_metadata_metrics

DOMAIN_DN = 'DC=corp,DC=example,DC=com'
DOMAIN_TAG = 'domain:corp.example.com'
DOMAIN_SID = 'S-1-5-21-1377283216-344919071-3415362939'
CONFIG_DN = f'CN=Configuration,{DOMAIN_DN}'
NETBIOS_NAME = 'ACME'
DC1_SERVICE = f'CN=NTDS Settings,CN=DC1,CN=Servers,CN=Default-First-Site-Name,CN=Sites,CN=Configuration,{DOMAIN_DN}'
DC2_SERVICE = f'CN=NTDS Settings,CN=DC2,CN=Servers,CN=Default-First-Site-Name,CN=Sites,CN=Configuration,{DOMAIN_DN}'

# {00112233-4455-6677-8899-aabbccddeeff} in the little-endian byte layout AD stores objectGUID in.
GUID_BYTES = bytes.fromhex('33221100554477668899aabbccddeeff')
GUID_STR = '00112233-4455-6677-8899-aabbccddeeff'
# S-1-5-32-544 (BUILTIN\Administrators) in binary SID form.
ADMINISTRATORS_SID_BYTES = bytes.fromhex('01020000000000052000000020020000')

JDOE_DN = f'CN=jdoe,OU=Engineering,OU=Users,{DOMAIN_DN}'
BOSS_DN = f'CN=boss,OU=Users,{DOMAIN_DN}'
DOMAIN_ADMINS_DN = f'CN=Domain Admins,CN=Users,{DOMAIN_DN}'
# Forest root domain, of which DOMAIN_DN is a child domain.
ROOT_DN = 'DC=example,DC=com'
ROOT_SID = 'S-1-5-21-111-222-333'
ENTERPRISE_ADMINS_DN = f'CN=Enterprise Admins,CN=Users,{ROOT_DN}'
ADMINISTRATORS_DN = f'CN=Administrators,CN=Builtin,{DOMAIN_DN}'
UTC = timezone.utc


def guid(n: int) -> bytes:
    return bytes([n]) * 16


def guid_str(n: int) -> str:
    return guid_to_str(guid(n))


def user_entry(n: int, dn: str, **attributes: list) -> Entry:
    entry = {
        'objectGUID': [guid(n)],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-{1000 + n}')],
        'sAMAccountName': [dn.split(',')[0][3:]],
        'distinguishedName': [dn],
        'userAccountControl': [512],
        'whenCreated': [datetime(2026, 10, 30, 8, 12, 44, tzinfo=UTC)],
    }
    entry.update(attributes)
    return entry


def computer_entry(n: int, name: str, **attributes: list) -> Entry:
    entry = {
        'objectGUID': [guid(n)],
        'distinguishedName': [f'CN={name},CN=Computers,{DOMAIN_DN}'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-{2000 + n}')],
        'sAMAccountName': [f'{name}$'],
        'name': [name],
        'whenCreated': [datetime(2026, 10, 30, 8, 12, 44, tzinfo=UTC)],
        'dNSHostName': [f'{name.lower()}.corp.example.com'],
        'userAccountControl': [4096],
    }
    entry.update(attributes)
    return entry


class FakeDirectory:
    """Stands in for ADSI. Answers only the queries the crawl is expected to make."""

    def __init__(
        self,
        *,
        server: str = DC1_SERVICE,
        pdc: str | None = DC1_SERVICE,
        users: Iterable[Entry] = (),
        computers: Iterable[Entry] = (),
        groups: Iterable[Entry] = (),
        nested_groups: dict[str | tuple[str, ...], list[Entry] | Exception] | None = None,
        nested_members: dict[str, list[Entry]] | None = None,
        netbios: str | None = NETBIOS_NAME,
        root_dn: str = DOMAIN_DN,
        root_groups: Iterable[Entry] = (),
        gc_nested: dict[str, list[Entry]] | None = None,
        gc_nested_groups: dict[str, list[Entry] | Exception] | None = None,
        gc_error: Exception | None = None,
    ):
        self.root_dn = root_dn
        self.root_groups = list(root_groups)
        self.gc_nested = gc_nested or {}
        self.gc_nested_groups = gc_nested_groups or {}
        self.gc_error = gc_error
        self.gc_searches = []
        self.server = server
        self.nested_groups = nested_groups or {}
        self.nested_members = nested_members or {}
        self.netbios = netbios
        self.pdc = pdc
        self.users = list(users)
        self.computers = list(computers)
        self.groups = list(groups)
        self.searches = []

    def read_root_dse(self, attribute: str) -> str:
        return {
            'defaultNamingContext': DOMAIN_DN,
            'configurationNamingContext': CONFIG_DN,
            'dsServiceName': self.server,
            'rootDomainNamingContext': self.root_dn,
        }[attribute]

    def read_object(self, dn: str, attributes: list[str], global_catalog: bool = False) -> Entry:
        if global_catalog:
            # Only a child domain needs the Global Catalog.
            assert self.root_dn != DOMAIN_DN and dn == self.root_dn
            if self.gc_error:
                raise self.gc_error
            return {'objectSid': [sid_to_bytes(ROOT_SID)]}
        assert dn == DOMAIN_DN
        return {'fSMORoleOwner': [self.pdc], 'objectSid': [sid_to_bytes(DOMAIN_SID)]}

    def search(
        self, base_dn: str, ldap_filter: str, attributes: list[str], global_catalog: bool = False
    ) -> Iterator[Entry]:
        if global_catalog:
            return self._search_global_catalog(base_dn, ldap_filter)
        self.searches.append(ldap_filter)
        if base_dn == f'CN=Partitions,{CONFIG_DN}':
            assert ldap_filter == crossref_filter(DOMAIN_DN)
            return iter([{'nETBIOSName': [self.netbios]}] if self.netbios else [])
        assert base_dn == DOMAIN_DN
        if ldap_filter == USER_FILTER:
            return iter(self.users)
        if ldap_filter == COMPUTER_FILTER:
            return iter(self.computers)
        if ldap_filter == privileged_group_filter(DOMAIN_SID):
            return iter(self.groups)
        for group in self.groups:
            group_dn = group.get('distinguishedName', [None])[0]
            if group_dn in self.nested_members and ldap_filter == nested_members_filter(group_dn):
                return iter(self.nested_members[group_dn])
            if ldap_filter == nested_groups_filter(group_dn):
                return iter(self.nested_groups.get(group_dn, []))
        for group_dns, nested_groups in self.nested_groups.items():
            # A tuple key stands for one search over several groups.
            if ldap_filter == nested_groups_filter(*(group_dns if isinstance(group_dns, tuple) else (group_dns,))):
                if isinstance(nested_groups, Exception):
                    raise nested_groups
                return iter(nested_groups)
        raise AssertionError(f'unexpected search filter {ldap_filter}')

    def _search_global_catalog(self, base_dn: str, ldap_filter: str) -> Iterator[Entry]:
        assert self.root_dn != DOMAIN_DN
        self.gc_searches.append(ldap_filter)
        if base_dn == self.root_dn and ldap_filter == forest_root_group_filter(ROOT_SID):
            return iter(self.root_groups)
        # Members are looked up in this domain only: other domains have their own PDC emulator.
        assert base_dn == DOMAIN_DN
        for group in self.root_groups:
            group_dn = group['distinguishedName'][0]
            if ldap_filter == nested_members_filter(group_dn):
                return iter(self.gc_nested.get(group_dn, []))
            if ldap_filter == nested_groups_filter(group_dn):
                nested_groups = self.gc_nested_groups.get(group_dn, [])
                if isinstance(nested_groups, Exception):
                    raise nested_groups
                return iter(nested_groups)
        raise AssertionError(f'unexpected Global Catalog search filter {ldap_filter}')


def decode_resources(aggregator: AggregatorStub) -> list[GenericResource]:
    resources = []
    for payload in aggregator.get_event_platform_events('genresources', parse_json=False):
        event = GenericResourceEvent()
        event.ParseFromString(payload)
        resources.append(event.resource)
    return resources


@pytest.fixture
def fake_directory(mocker):
    def install(directory):
        mocker.patch('datadog_checks.active_directory.directory.AdsiDirectory', return_value=directory)
        return directory

    return install


@pytest.fixture
def clock(mocker):
    mock_time = mocker.patch('datadog_checks.active_directory.directory.time')
    mock_time.time.return_value = 1_800_000_000
    return mock_time.time


# --- value conversions -------------------------------------------------------------------------


def test_guid_to_str_uses_ad_byte_order():
    # A wrong byte order produces an ID that matches nothing else that reports the same object.
    assert guid_to_str(GUID_BYTES) == GUID_STR


def test_sid_conversion_matches_windows_string_form():
    # The SID string must equal the TargetUserSid Windows writes into logon events.
    assert sid_to_str(ADMINISTRATORS_SID_BYTES) == 'S-1-5-32-544'
    assert sid_to_bytes('S-1-5-32-544') == ADMINISTRATORS_SID_BYTES
    user_sid = f'{DOMAIN_SID}-1104'
    assert sid_to_str(sid_to_bytes(user_sid)) == user_sid


@pytest.mark.parametrize(
    'value, expected',
    [
        pytest.param(None, None, id='attribute_missing'),
        pytest.param(0, None, id='never_zero'),
        pytest.param(0x7FFFFFFFFFFFFFFF, None, id='never_max'),
        pytest.param(116444736000000000, '1970-01-01T00:00:00Z', id='unix_epoch'),
        pytest.param(134380845000000000, '2026-11-02T09:15:00Z', id='recent'),
        # Past year 9999: unrepresentable, and one such account must not fail the whole crawl.
        pytest.param(0x7FFFFFFFFFFFFFFE, None, id='beyond_year_9999'),
    ],
)
def test_filetime_to_iso(value, expected):
    assert filetime_to_iso(value) == expected


@pytest.mark.parametrize(
    'dn, domain, ou_path',
    [
        pytest.param(JDOE_DN, 'corp.example.com', 'Users/Engineering', id='nested_ous'),
        pytest.param(f'CN=PC1,CN=Computers,{DOMAIN_DN}', 'corp.example.com', 'Computers', id='container'),
        pytest.param(
            'CN=Doe\\, John,OU=Sales\\, EMEA,DC=corp,DC=example,DC=com',
            'corp.example.com',
            'Sales, EMEA',
            id='escaped_commas',
        ),
        pytest.param(f'CN=root,{DOMAIN_DN}', 'corp.example.com', '', id='domain_root'),
        # The comma after an escaped backslash is a real separator.
        pytest.param(
            'CN=x,OU=Ops\\\\,DC=corp,DC=example,DC=com', 'corp.example.com', 'Ops\\', id='value_ending_in_backslash'
        ),
    ],
)
def test_dn_parsing(dn, domain, ou_path):
    assert domain_from_dn(dn) == domain
    assert ou_path_from_dn(dn) == ou_path


def test_escape_filter_value_escapes_ldap_specials():
    # An unescaped "(" in a group name would break or alter the privileged-member query.
    assert escape_filter_value('CN=Ops (tier*0)\\x') == 'CN=Ops \\28tier\\2a0\\29\\5cx'


def test_nested_members_filter_escapes_group_dn():
    # Group DNs may contain parentheses; unescaped they change which users are marked privileged.
    assert nested_members_filter('CN=Ops (EU),DC=corp') == (
        f'(&{USER_FILTER}(memberOf:1.2.840.113556.1.4.1941:=CN=Ops \\28EU\\29,DC=corp))'
    )


@pytest.mark.parametrize(
    'name',
    [
        pytest.param('Ops', id='ascii'),
        # Two bytes per character: a bound counted in characters would let three of these through.
        pytest.param('\u00e9' * 100, id='non-ascii'),
    ],
)
def test_nested_groups_filters_stay_within_the_byte_bound(monkeypatch, name):
    # A DC drops the connection on a request past its MaxReceiveBuffer, which loses the whole local expansion.
    dns = [f'CN={name}{i},DC=corp' for i in range(5)]
    bound = len(nested_groups_filter(dns[0], dns[1]).encode())
    monkeypatch.setattr('datadog_checks.active_directory.directory.MAX_FILTER_BYTES', bound)

    assert list(nested_groups_filters(dns)) == [
        nested_groups_filter(dns[0], dns[1]),
        nested_groups_filter(dns[2], dns[3]),
        nested_groups_filter(dns[4]),
    ]


def test_nested_groups_filter_matches_groups_nested_in_any_of_several_groups():
    # Joined with AND, the filter would only find groups nested in every listed group, and members of the groups
    # nested in only one of them would not be marked privileged.
    assert nested_groups_filter('CN=A,DC=corp', 'CN=B (EU),DC=corp') == (
        '(&(objectCategory=group)(|(memberOf:1.2.840.113556.1.4.1941:=CN=A,DC=corp)'
        '(memberOf:1.2.840.113556.1.4.1941:=CN=B \\28EU\\29,DC=corp)))'
    )


def test_nested_groups_filters_use_one_filter_within_the_default_bound():
    # Splitting more than needed would multiply the searches on the PDC emulator.
    dns = [f'CN=Group{i},OU=Groups,{DOMAIN_DN}' for i in range(1000)]
    assert list(nested_groups_filters(dns)) == [nested_groups_filter(*dns)]


class FakeSearcher:
    """Stands in for an ADSI IDirectorySearch returning the given rows of {column name: values}."""

    def __init__(self, rows: list[dict[str, list]]):
        self.rows = rows
        self.index = -1

    def SetSearchPreference(self, prefs: list) -> None:
        pass

    def ExecuteSearch(self, ldap_filter: str, attributes: list[str]) -> int:
        return 1

    def GetNextRow(self, handle: int) -> int:
        self.index += 1
        if self.index >= len(self.rows):
            return adsicon.S_ADS_NOMORE_ROWS
        self.columns = iter(list(self.rows[self.index]))
        return 0

    def GetNextColumnName(self, handle: int) -> str | None:
        return next(self.columns, None)

    def GetColumn(self, handle: int, name: str) -> tuple[str, int, list[tuple[object, int]]]:
        return name, 3, [(value, 3) for value in self.rows[self.index][name]]

    def CloseSearchHandle(self, handle: int) -> None:
        pass


def test_adsi_search_reads_every_value_range(mocker):
    # Past AD's per-attribute limit, values arrive as `memberOf;range=0-1499`; reading only `memberOf` drops them all.
    # Large attributes take several follow-up reads, each returning the next range, until one ends in `*`.
    dn = 'CN=big/user,OU=Users,DC=corp'
    searchers = {
        'LDAP://dc1/DC=corp': [
            FakeSearcher([{'ADsPath': ['LDAP://dc1/x'], 'distinguishedName': [dn], 'memberOf;range=0-1': ['g1', 'g2']}])
        ],
        # The rest is read from the object itself; `/` must be escaped in an ADsPath.
        'LDAP://dc1/CN=big\\/user,OU=Users,DC=corp': [
            FakeSearcher([{'distinguishedName': [dn], 'memberOf;range=2-3': ['g3', 'g4']}]),
            FakeSearcher([{'distinguishedName': [dn], 'memberOf;range=4-*': ['g5']}]),
        ],
    }
    mocker.patch('win32api.GetComputerNameEx', return_value='dc1')
    mocker.patch('win32com.adsi.ADsGetObject', side_effect=lambda path, iid: searchers[path].pop(0))

    entries = list(AdsiDirectory().search('DC=corp', '(objectClass=user)', ['distinguishedName', 'memberOf']))

    assert entries == [{'distinguishedName': [dn], 'memberOf': ['g1', 'g2', 'g3', 'g4', 'g5']}]


def test_adsi_search_reads_every_value_range_when_a_follow_up_omits_the_dn(mocker):
    # The entry keeps its DN from the first row and is sent, so stopping at a follow-up without one would send a
    # truncated memberOf, and a privileged group in the unread values would go unreported.
    dn = 'CN=big,OU=Users,DC=corp'
    searchers = {
        'LDAP://dc1/DC=corp': [FakeSearcher([{'distinguishedName': [dn], 'memberOf;range=0-1': ['g1', 'g2']}])],
        f'LDAP://dc1/{dn}': [
            FakeSearcher([{'memberOf;range=2-3': ['g3', 'g4']}]),
            FakeSearcher([{'memberOf;range=4-*': ['g5']}]),
        ],
    }
    mocker.patch('win32api.GetComputerNameEx', return_value='dc1')
    mocker.patch('win32com.adsi.ADsGetObject', side_effect=lambda path, iid: searchers[path].pop(0))

    entries = list(AdsiDirectory().search('DC=corp', '(objectClass=user)', ['distinguishedName', 'memberOf']))

    assert entries == [{'distinguishedName': [dn], 'memberOf': ['g1', 'g2', 'g3', 'g4', 'g5']}]


def test_adsi_search_without_dn_does_not_stop_the_search(mocker):
    # An ACL can hide the DN that the rest of a large attribute is read from; the rows after it must still be read.
    dn = 'CN=other,OU=Users,DC=corp'
    searchers = {
        'LDAP://dc1/DC=corp': [
            FakeSearcher(
                [
                    {'objectGUID': [b'1'], 'memberOf;range=0-1': ['g1', 'g2']},
                    {'objectGUID': [b'2'], 'distinguishedName': [dn], 'memberOf': ['g3']},
                ]
            )
        ],
    }
    mocker.patch('win32api.GetComputerNameEx', return_value='dc1')
    mocker.patch('win32com.adsi.ADsGetObject', side_effect=lambda path, iid: searchers[path].pop(0))

    entries = list(
        AdsiDirectory().search('DC=corp', '(objectClass=user)', ['objectGUID', 'distinguishedName', 'memberOf'])
    )

    assert entries == [
        {'objectGUID': [b'1'], 'memberOf': ['g1', 'g2']},
        {'objectGUID': [b'2'], 'distinguishedName': [dn], 'memberOf': ['g3']},
    ]


def test_adsi_global_catalog_search_binds_to_the_global_catalog(mocker):
    # Serverless `GC://` finds a Global Catalog in the Agent's forest; naming a child domain can fail to locate one.
    paths = []
    searcher = FakeSearcher([{'objectSid': [b'sid']}])
    mocker.patch('win32api.GetComputerNameEx', return_value='dc1.corp.example.com')
    mocker.patch('win32com.adsi.ADsGetObject', side_effect=lambda path, iid: paths.append(path) or searcher)

    entry = AdsiDirectory().read_object(ROOT_DN, ['objectSid'], global_catalog=True)

    assert entry == {'objectSid': [b'sid']}
    assert paths == [f'GC://{ROOT_DN}']


def test_column_values_normalizes_adsi_buffers():
    # ADSI returns binary attributes as memoryview; the record builders expect bytes.
    assert column_values([(memoryview(GUID_BYTES), 8), ('jdoe', 3)]) == [GUID_BYTES, 'jdoe']


# --- record mapping ----------------------------------------------------------------------------


def test_build_user_record_full():
    entry = user_entry(
        1,
        JDOE_DN,
        objectSid=[sid_to_bytes(f'{DOMAIN_SID}-1104')],
        lastLogonTimestamp=[134380845000000000],
        pwdLastSet=[134378215640000000],
        memberOf=[DOMAIN_ADMINS_DN],
        adminCount=[1],
        servicePrincipalName=['HTTP/web.corp.example.com'],
        department=['Engineering'],
        title=['SRE'],
        manager=[BOSS_DN],
        userPrincipalName=['jdoe@corp.example.com'],
        mail=['john.doe@example.com'],
        employeeID=['E1234'],
        givenName=['John'],
        sn=['Doe'],
        displayName=['John Doe'],
        physicalDeliveryOfficeName=['Paris'],
        accountExpires=[134380845000000000],
        objectClass=['top', 'person', 'organizationalPerson', 'user'],
        # Secrets must never reach the payload even if the directory returns them.
        unicodePwd=[b'secret'],
        lastLogon=[134380845000000000],
    )
    record = build_user_record(
        entry,
        {BOSS_DN.lower(): guid_str(2)},
        {guid_str(1): {'Domain Admins'}},
        domain_netbios_name=NETBIOS_NAME,
        domain_sid=DOMAIN_SID,
    )

    assert record == {
        'id': guid_str(1),
        'sid': f'{DOMAIN_SID}-1104',
        'account_name': 'jdoe',
        'user_principal_name': 'jdoe@corp.example.com',
        'email': 'john.doe@example.com',
        'employee_id': 'E1234',
        'given_name': 'John',
        'surname': 'Doe',
        'full_display_name': 'John Doe',
        'domain': 'corp.example.com',
        'domain_netbios_name': NETBIOS_NAME,
        'domain_sid': DOMAIN_SID,
        'ou_path': 'Users/Engineering',
        'account': {
            'enabled': True,
            'locked': False,
            'expires_at': '2026-11-02T09:15:00Z',
            'password_never_expires': False,
            'password_not_required': False,
            'preauth_not_required': False,
        },
        'created_at': '2026-10-30T08:12:44Z',
        'last_logon_at': '2026-11-02T09:15:00Z',
        'password_last_set_at': '2026-10-30T08:12:44Z',
        'groups': {'member_of': [DOMAIN_ADMINS_DN]},
        'privilege': {'is_privileged': True, 'privileged_groups': ['Domain Admins'], 'admin_count': True},
        'service_account': {'service_principal_names': ['HTTP/web.corp.example.com'], 'managed': False},
        'organization': {'department': 'Engineering', 'title': 'SRE', 'office': 'Paris', 'manager_id': guid_str(2)},
    }


def test_build_user_record_minimal_entry():
    # A fresh account has no logon, groups, SPNs or org data; the record must still be complete.
    record = build_user_record(user_entry(1, JDOE_DN), {}, {})

    assert record['user_principal_name'] is None
    assert record['email'] is None
    assert record['employee_id'] is None
    assert record['given_name'] is None
    assert record['surname'] is None
    assert record['full_display_name'] is None
    assert record['domain_netbios_name'] is None
    assert record['domain_sid'] is None
    assert record['account']['expires_at'] is None
    assert record['last_logon_at'] is None
    assert record['password_last_set_at'] is None
    assert record['groups'] == {'member_of': []}
    assert record['privilege'] == {'is_privileged': False, 'privileged_groups': [], 'admin_count': False}
    assert record['service_account'] == {'service_principal_names': [], 'managed': False}
    assert record['organization'] == {'department': None, 'title': None, 'office': None, 'manager_id': None}


@pytest.mark.parametrize(
    'when_created',
    [
        pytest.param(datetime(2026, 10, 30, 8, 12, 44, tzinfo=UTC), id='utc'),
        pytest.param(datetime(2026, 10, 30, 10, 12, 44, tzinfo=timezone(timedelta(hours=2))), id='offset'),
        pytest.param(datetime(2026, 10, 30, 8, 12, 44), id='naive_is_utc'),
    ],
)
def test_build_user_record_created_at_is_utc(when_created):
    record = build_user_record(user_entry(1, JDOE_DN, whenCreated=[when_created]), {}, {})
    assert record['created_at'] == '2026-10-30T08:12:44Z'


@pytest.mark.parametrize(
    'uac, expected',
    [
        pytest.param(0x200, {}, id='normal'),
        pytest.param(0x202, {'enabled': False}, id='disabled'),
        pytest.param(0x10200, {'password_never_expires': True}, id='password_never_expires'),
        pytest.param(0x220, {'password_not_required': True}, id='password_not_required'),
        pytest.param(0x400200, {'preauth_not_required': True}, id='preauth_not_required'),
        pytest.param(0x10202, {'enabled': False, 'password_never_expires': True}, id='combined'),
    ],
)
def test_build_user_record_account_flags(uac, expected):
    # Each flag is read from its own userAccountControl bit; a wrong mask hides or invents posture risk.
    defaults = {
        'enabled': True,
        'locked': False,
        'expires_at': None,
        'password_never_expires': False,
        'password_not_required': False,
        'preauth_not_required': False,
    }
    record = build_user_record(user_entry(1, JDOE_DN, userAccountControl=[uac]), {}, {})
    assert record['account'] == {**defaults, **expected}


@pytest.mark.parametrize(
    'admin_count, groups, expected',
    [
        pytest.param(
            None, set(), {'is_privileged': False, 'privileged_groups': [], 'admin_count': False}, id='regular'
        ),
        # AD never clears adminCount when an account leaves a protected group, so it alone is not privilege.
        pytest.param(
            [1], set(), {'is_privileged': False, 'privileged_groups': [], 'admin_count': True}, id='stale_admin_count'
        ),
        pytest.param(
            None,
            {'Domain Admins', 'Backup Operators'},
            {'is_privileged': True, 'privileged_groups': ['Backup Operators', 'Domain Admins'], 'admin_count': False},
            id='nested_groups_sorted',
        ),
    ],
)
def test_build_user_record_privilege(admin_count, groups, expected):
    extra = {'adminCount': admin_count} if admin_count is not None else {}
    record = build_user_record(user_entry(1, JDOE_DN, **extra), {}, {guid_str(1): groups})
    assert record['privilege'] == expected


def test_build_user_record_merges_primary_group_privilege():
    # AD keeps the primary group out of memberOf, so a Domain Admins primary group must still count as privileged.
    entry = user_entry(1, JDOE_DN, primaryGroupID=[512])
    record = build_user_record(entry, {}, {guid_str(1): {'Backup Operators'}}, None, {512: {'Domain Admins'}})
    assert record['privilege']['privileged_groups'] == ['Backup Operators', 'Domain Admins']


@pytest.mark.parametrize(
    'computed_uac, locked',
    [
        pytest.param(None, False, id='attribute_missing'),
        pytest.param([0], False, id='not_locked'),
        pytest.param([0x10], True, id='locked'),
        pytest.param([0x800010], True, id='locked_and_password_expired'),
        pytest.param([0x800000], False, id='password_expired_only'),
    ],
)
def test_build_user_record_locked(computed_uac, locked):
    # Lockout lives in the computed attribute, not in userAccountControl; reading the wrong bit hides lockouts.
    extra = {'msDS-User-Account-Control-Computed': computed_uac} if computed_uac is not None else {}
    record = build_user_record(user_entry(1, JDOE_DN, **extra), {}, {})
    assert record['account']['locked'] is locked


@pytest.mark.parametrize(
    'object_class, managed',
    [
        pytest.param(['top', 'person', 'organizationalPerson', 'user'], False, id='user'),
        pytest.param(['top', 'user', 'computer', 'msDS-GroupManagedServiceAccount'], True, id='gmsa'),
        pytest.param(['top', 'user', 'computer', 'msDS-ManagedServiceAccount'], True, id='msa'),
    ],
)
def test_build_user_record_managed_service_account(object_class, managed):
    # gMSAs and MSAs are non-human identities even when they have no SPN.
    record = build_user_record(user_entry(1, JDOE_DN, objectClass=object_class), {}, {})
    assert record['service_account']['managed'] is managed


def test_build_user_record_manager_outside_crawl():
    # A manager in another domain is not in the DN map; we report no ID rather than a wrong one.
    record = build_user_record(user_entry(1, JDOE_DN, manager=['CN=x,DC=other,DC=com']), {}, {})
    assert record['organization']['manager_id'] is None


def test_build_user_record_manager_dn_case_insensitive():
    record = build_user_record(user_entry(1, JDOE_DN, manager=[BOSS_DN.upper()]), {BOSS_DN.lower(): guid_str(2)}, {})
    assert record['organization']['manager_id'] == guid_str(2)


def test_build_computer_record_full():
    entry = computer_entry(
        3,
        'WEB1',
        operatingSystem=['Windows Server 2022 Datacenter'],
        operatingSystemVersion=['10.0 (20348)'],
        lastLogonTimestamp=[134380845000000000],
        userAccountControl=[4096 | 0x80000],
        **{'msDS-AllowedToDelegateTo': ['cifs/fs1.corp.example.com']},
    )
    assert build_computer_record(entry, domain_netbios_name=NETBIOS_NAME, domain_sid=DOMAIN_SID) == {
        'id': guid_str(3),
        'sid': f'{DOMAIN_SID}-2003',
        'account_name': 'WEB1$',
        'computer_name': 'WEB1',
        'hostname': 'web1.corp.example.com',
        'domain': 'corp.example.com',
        'domain_netbios_name': NETBIOS_NAME,
        'domain_sid': DOMAIN_SID,
        'ou_path': 'Computers',
        'role': 'member',
        'created_at': '2026-10-30T08:12:44Z',
        'enabled': True,
        'os': {'name': 'Windows Server 2022 Datacenter', 'version': '10.0 (20348)'},
        'last_logon_at': '2026-11-02T09:15:00Z',
        'delegation': {'unconstrained': True, 'allowed_targets': ['cifs/fs1.corp.example.com']},
    }


def test_build_computer_record_prestaged_account():
    # Pre-staged computer accounts have no hostname, OS or logon until the machine joins.
    entry = computer_entry(3, 'NEW1', userAccountControl=[4098])
    del entry['dNSHostName']
    record = build_computer_record(entry)

    assert record['hostname'] is None
    assert record['computer_name'] == 'NEW1'
    assert record['domain_sid'] is None
    assert record['enabled'] is False
    assert record['os'] == {'name': None, 'version': None}
    assert record['last_logon_at'] is None
    assert record['delegation'] == {'unconstrained': False, 'allowed_targets': []}


@pytest.mark.parametrize(
    'uac, role',
    [
        pytest.param(0x1000, 'member', id='workstation_or_server'),
        pytest.param(0x82000, 'domain_controller', id='domain_controller'),
        pytest.param(0x5001000, 'read_only_domain_controller', id='read_only_domain_controller'),
    ],
)
def test_build_computer_record_role(uac, role):
    # DCs always have unconstrained delegation; without the role they look like the riskiest machines.
    record = build_computer_record(computer_entry(3, 'DC1', userAccountControl=[uac]))
    assert record['role'] == role


# --- check -------------------------------------------------------------------------------------


def test_routes_directory_instances_to_directory_check():
    check = ActiveDirectoryCheck('active_directory', {}, [{'collect_directory': True}])
    assert isinstance(check, ActiveDirectoryDirectoryCheck)


def test_non_pdc_domain_controller_sends_nothing(aggregator, dd_run_check, fake_directory, clock):
    directory = fake_directory(FakeDirectory(server=DC2_SERVICE, users=[user_entry(1, JDOE_DN)]))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True, 'tags': ['team:x']}])
    dd_run_check(check)

    assert directory.searches == []
    assert decode_resources(aggregator) == []
    aggregator.assert_metric('active_directory.directory.is_pdc_emulator', 0, tags=['team:x', DOMAIN_TAG])
    aggregator.assert_metric('active_directory.directory.records', count=0)


@pytest.mark.parametrize(
    'instance, ttl',
    [
        pytest.param({}, 3 * 3600, id='default_interval'),
        pytest.param({'min_collection_interval': 7200, 'tags': ['team:x']}, 3 * 7200, id='custom_interval_and_tags'),
        pytest.param({'tags': None}, 3 * 3600, id='empty_tags'),
    ],
)
def test_pdc_sends_all_users_and_computers(aggregator, dd_run_check, fake_directory, clock, instance, ttl):
    fake_directory(
        FakeDirectory(
            users=[user_entry(1, JDOE_DN, manager=[BOSS_DN]), user_entry(2, BOSS_DN, memberOf=[DOMAIN_ADMINS_DN])],
            computers=[computer_entry(3, 'WEB1')],
            groups=[
                {
                    'distinguishedName': [DOMAIN_ADMINS_DN],
                    'sAMAccountName': ['Domain Admins'],
                    'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
                }
            ],
        )
    )
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True, **instance}])
    dd_run_check(check)

    resources = {r.key: r for r in decode_resources(aggregator)}
    assert sorted((r.type, k) for k, r in resources.items()) == [
        ('active_directory_computer', guid_str(3)),
        ('active_directory_user', guid_str(1)),
        ('active_directory_user', guid_str(2)),
    ]
    for resource in resources.values():
        assert resource.seen_at.seconds == 1_800_000_000
        assert resource.expire_at.seconds == 1_800_000_000 + ttl

    jdoe = json.loads(resources[guid_str(1)].fields_json)
    boss = json.loads(resources[guid_str(2)].fields_json)
    web1 = json.loads(resources[guid_str(3)].fields_json)
    assert jdoe['domain_netbios_name'] == web1['domain_netbios_name'] == NETBIOS_NAME
    assert jdoe['domain_sid'] == web1['domain_sid'] == DOMAIN_SID
    assert jdoe['account_name'] == 'jdoe'
    assert jdoe['organization']['manager_id'] == guid_str(2)
    assert jdoe['privilege']['is_privileged'] is False
    assert boss['privilege'] == {'is_privileged': True, 'privileged_groups': ['Domain Admins'], 'admin_count': False}

    tags = (instance.get('tags') or []) + [DOMAIN_TAG]
    aggregator.assert_metric('active_directory.directory.is_pdc_emulator', 1, tags=tags)
    aggregator.assert_metric('active_directory.directory.records', 2, tags=tags + ['record_type:active_directory_user'])
    aggregator.assert_metric(
        'active_directory.directory.records', 1, tags=tags + ['record_type:active_directory_computer']
    )
    aggregator.assert_metrics_using_metadata(get_metadata_metrics())
    aggregator.assert_all_metrics_covered()


def test_unreadable_privileged_group_entries_do_not_stop_the_crawl(
    aggregator, dd_run_check, fake_directory, clock, caplog
):
    # A nested group the Agent account can't fully read must not stop the snapshot, which would then expire.
    domain_admins = {
        'distinguishedName': [DOMAIN_ADMINS_DN],
        'sAMAccountName': ['Domain Admins'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
    }
    nested_without_sid = {'distinguishedName': [f'CN=Tier0,OU=Groups,{DOMAIN_DN}']}
    fake_directory(
        FakeDirectory(
            users=[user_entry(1, JDOE_DN), user_entry(2, BOSS_DN, memberOf=[DOMAIN_ADMINS_DN])],
            groups=[domain_admins],
            nested_groups={DOMAIN_ADMINS_DN: [nested_without_sid]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json) for r in decode_resources(aggregator)}
    assert records[guid_str(2)]['privilege']['privileged_groups'] == ['Domain Admins']
    assert records[guid_str(1)]['privilege']['is_privileged'] is False
    # Its primary-group members can no longer be matched, so this must be visible.
    assert f'Cannot read the SID of CN=Tier0,OU=Groups,{DOMAIN_DN}' in caplog.text


@pytest.mark.parametrize('missing', ['distinguishedName', 'sAMAccountName'])
def test_unreadable_privileged_group_is_skipped(aggregator, dd_run_check, fake_directory, clock, caplog, missing):
    # One unreadable group must neither fail the crawl nor drop the records of users in other privileged groups.
    domain_admins = {
        'distinguishedName': [DOMAIN_ADMINS_DN],
        'sAMAccountName': ['Domain Admins'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
    }
    unreadable = {
        'distinguishedName': [f'CN=Administrators,CN=Builtin,{DOMAIN_DN}'],
        'sAMAccountName': ['Administrators'],
        'objectSid': [sid_to_bytes('S-1-5-32-544')],
    }
    del unreadable[missing]
    fake_directory(
        FakeDirectory(
            users=[user_entry(2, BOSS_DN, memberOf=[DOMAIN_ADMINS_DN, f'CN=Administrators,CN=Builtin,{DOMAIN_DN}'])],
            groups=[domain_admins, unreadable],
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json) for r in decode_resources(aggregator)}
    assert records[guid_str(2)]['privilege']['privileged_groups'] == ['Domain Admins']
    assert 'Cannot read privileged group' in caplog.text


def test_nested_membership_is_read_from_member_of(aggregator, dd_run_check, fake_directory, clock):
    # memberOf lists only direct groups, so a user in a group nested in Domain Admins must still count as privileged.
    tier0_dn = f'CN=Tier0,OU=Groups,{DOMAIN_DN}'
    domain_admins = {
        'distinguishedName': [DOMAIN_ADMINS_DN],
        'sAMAccountName': ['Domain Admins'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
    }
    tier0 = {'distinguishedName': [tier0_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1500')]}
    directory = fake_directory(
        FakeDirectory(
            users=[
                # DNs compare case-insensitively in AD.
                user_entry(1, JDOE_DN, memberOf=[tier0_dn.upper()]),
                user_entry(2, BOSS_DN, memberOf=[f'CN=Staff,OU=Groups,{DOMAIN_DN}']),
            ],
            groups=[domain_admins],
            nested_groups={DOMAIN_ADMINS_DN: [tier0]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json) for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privilege']['privileged_groups'] == ['Domain Admins']
    assert records[guid_str(2)]['privilege']['is_privileged'] is False
    # Per-group in-chain user searches across the domain load the PDC emulator on every crawl; memberOf replaces them.
    assert not [f for f in directory.searches if f.startswith(f'(&{USER_FILTER}(memberOf:')]


def test_nested_group_without_dn_falls_back_to_the_in_chain_member_search(
    aggregator, dd_run_check, fake_directory, clock
):
    # memberOf can't be matched to a nested group whose DN an ACL hides, so its members would silently lose their
    # privilege. The in-chain member search follows the membership links instead, for that privileged group only.
    domain_admins = {
        'distinguishedName': [DOMAIN_ADMINS_DN],
        'sAMAccountName': ['Domain Admins'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
    }
    administrators = {
        'distinguishedName': [ADMINISTRATORS_DN],
        'sAMAccountName': ['Administrators'],
        'objectSid': [sid_to_bytes('S-1-5-32-544')],
    }
    hidden_dn = {'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1500')]}
    directory = fake_directory(
        FakeDirectory(
            users=[user_entry(1, JDOE_DN, memberOf=[f'CN=Tier0,OU=Groups,{DOMAIN_DN}']), user_entry(2, BOSS_DN)],
            groups=[domain_admins, administrators],
            nested_groups={DOMAIN_ADMINS_DN: [hidden_dn], ADMINISTRATORS_DN: []},
            nested_members={DOMAIN_ADMINS_DN: [{'objectGUID': [guid(1)]}]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Domain Admins']
    assert records[guid_str(2)]['is_privileged'] is False
    # Each in-chain search is domain-wide on the PDC emulator, so only the group with a hidden DN pays for one.
    assert [f for f in directory.searches if f.startswith(f'(&{USER_FILTER}(memberOf:')] == [
        nested_members_filter(DOMAIN_ADMINS_DN)
    ]


def test_child_domain_users_are_privileged_through_forest_root_groups(aggregator, dd_run_check, fake_directory, clock):
    # Enterprise Admins and Schema Admins exist only in the forest root, so a child-domain search can't find them.
    enterprise_admins = {
        'distinguishedName': [ENTERPRISE_ADMINS_DN],
        'sAMAccountName': ['Enterprise Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-519')],
    }
    tier0 = {
        'distinguishedName': [f'CN=Tier0,OU=Groups,{DOMAIN_DN}'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1105')],
    }
    # The Global Catalog also returns groups of domains below this one; their RIDs mean nothing here.
    grandchild_group = {
        'distinguishedName': [f'CN=DevOps,OU=Groups,DC=dev,{DOMAIN_DN}'],
        'objectSid': [sid_to_bytes('S-1-5-21-444-555-666-1106')],
    }
    directory = fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[
                user_entry(1, JDOE_DN),
                user_entry(2, BOSS_DN),
                user_entry(3, f'CN=ops,{DOMAIN_DN}', primaryGroupID=[1105]),
                user_entry(4, f'CN=unrelated,{DOMAIN_DN}', primaryGroupID=[1106]),
            ],
            root_groups=[enterprise_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: [{'objectGUID': [guid(2)]}]},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [tier0, grandchild_group]},
            nested_groups={f'CN=Tier0,OU=Groups,{DOMAIN_DN}': []},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['is_privileged'] is False
    assert records[guid_str(2)]['privileged_groups'] == ['Enterprise Admins']
    # A child-domain group nested in Enterprise Admins can be a primary group, which memberOf never shows.
    assert records[guid_str(3)]['privileged_groups'] == ['Enterprise Admins']
    # Same RID as the other domain's privileged group, but a different group: not privileged.
    assert records[guid_str(4)]['is_privileged'] is False
    assert directory.gc_searches[0] == forest_root_group_filter(ROOT_SID)


def test_child_global_groups_in_forest_root_groups_are_expanded_locally(
    aggregator, dd_run_check, fake_directory, clock
):
    # A Global Catalog outside this domain holds no members of its global groups, so the in-chain member search there
    # misses users who reach Enterprise Admins through one; this domain's own DC has them in memberOf.
    enterprise_admins = {
        'distinguishedName': [ENTERPRISE_ADMINS_DN],
        'sAMAccountName': ['Enterprise Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-519')],
    }
    tier0_dn, ops_dn = f'CN=Tier0,OU=Groups,{DOMAIN_DN}', f'CN=Ops,OU=Groups,{DOMAIN_DN}'
    tier0 = {'distinguishedName': [tier0_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1105')]}
    ops = {'distinguishedName': [ops_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1107')]}
    fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[
                user_entry(1, JDOE_DN, memberOf=[tier0_dn]),
                user_entry(2, BOSS_DN, memberOf=[ops_dn]),
                user_entry(3, f'CN=ops,{DOMAIN_DN}', primaryGroupID=[1107]),
            ],
            root_groups=[enterprise_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: []},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [tier0]},
            # Ops is nested in Tier0, which the Global Catalog can't see; only this domain's DC can.
            nested_groups={tier0_dn: [ops]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(2)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(3)]['privileged_groups'] == ['Enterprise Admins']


def enterprise_admins_with_nested_groups() -> tuple[Entry, tuple[str, str, str], tuple[Entry, Entry, Entry]]:
    """Enterprise Admins, and three child-domain groups that can be nested in it: Tier0, Ops and Deep."""
    enterprise_admins = {
        'distinguishedName': [ENTERPRISE_ADMINS_DN],
        'sAMAccountName': ['Enterprise Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-519')],
    }
    tier0_dn, ops_dn, deep_dn = (f'CN={name},OU=Groups,{DOMAIN_DN}' for name in ('Tier0', 'Ops', 'Deep'))
    tier0 = {'distinguishedName': [tier0_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1105')]}
    ops = {'distinguishedName': [ops_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1107')]}
    deep = {'distinguishedName': [deep_dn], 'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1108')]}
    return enterprise_admins, (tier0_dn, ops_dn, deep_dn), (tier0, ops, deep)


def test_local_expansion_is_one_search_per_forest_root_group(aggregator, dd_run_check, fake_directory, clock):
    # The Global Catalog returns every group nested at any depth; a local search per group would repeat the deeper
    # ones and multiply the load on the PDC emulator.
    enterprise_admins, (tier0_dn, ops_dn, deep_dn), (tier0, ops, deep) = enterprise_admins_with_nested_groups()
    directory = fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[user_entry(1, JDOE_DN, memberOf=[deep_dn]), user_entry(2, BOSS_DN, memberOf=[ops_dn])],
            root_groups=[enterprise_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: []},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [tier0, ops]},
            # Ops is also returned by the local search, since it is nested in Tier0.
            nested_groups={(tier0_dn, ops_dn): [ops, deep]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(2)]['privileged_groups'] == ['Enterprise Admins']
    assert directory.searches.count(nested_groups_filter(tier0_dn, ops_dn)) == 1


def test_nested_group_without_dn_keeps_its_rid_and_the_other_root_groups(
    aggregator, dd_run_check, fake_directory, clock
):
    # A group whose DN is unreadable can't be expanded, but its RID still matches primary groups, and it must not stop
    # the other forest root groups from being read.
    enterprise_admins = {
        'distinguishedName': [ENTERPRISE_ADMINS_DN],
        'sAMAccountName': ['Enterprise Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-519')],
    }
    schema_admins_dn = f'CN=Schema Admins,CN=Users,{ROOT_DN}'
    schema_admins = {
        'distinguishedName': [schema_admins_dn],
        'sAMAccountName': ['Schema Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-518')],
    }
    without_dn = {'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-1105')]}
    fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[user_entry(1, JDOE_DN, primaryGroupID=[1105]), user_entry(2, BOSS_DN)],
            root_groups=[enterprise_admins, schema_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: [], schema_admins_dn: [{'objectGUID': [guid(2)]}]},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [without_dn], schema_admins_dn: []},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(2)]['privileged_groups'] == ['Schema Admins']


def test_local_expansion_is_split_when_the_filter_is_too_large(
    aggregator, dd_run_check, fake_directory, clock, monkeypatch
):
    # Past the byte bound the expansion runs as several searches, and groups found by any of them still count.
    enterprise_admins, (tier0_dn, ops_dn, deep_dn), (tier0, ops, deep) = enterprise_admins_with_nested_groups()
    monkeypatch.setattr(
        'datadog_checks.active_directory.directory.MAX_FILTER_BYTES', len(nested_groups_filter(tier0_dn).encode())
    )
    directory = fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[user_entry(1, JDOE_DN, memberOf=[deep_dn]), user_entry(2, BOSS_DN, memberOf=[ops_dn])],
            root_groups=[enterprise_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: []},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [tier0, ops]},
            nested_groups={tier0_dn: [ops], ops_dn: [deep]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(2)]['privileged_groups'] == ['Enterprise Admins']
    assert directory.searches.count(nested_groups_filter(tier0_dn)) == 1
    assert directory.searches.count(nested_groups_filter(ops_dn)) == 1


def test_failed_local_batch_keeps_the_memberships_already_collected(
    aggregator, dd_run_check, fake_directory, clock, monkeypatch, caplog
):
    # One failed search must not drop the groups the Global Catalog and the other batches already returned, nor the
    # forest root groups read after it.
    enterprise_admins, (tier0_dn, ops_dn, deep_dn), (tier0, ops, deep) = enterprise_admins_with_nested_groups()
    schema_admins_dn = f'CN=Schema Admins,CN=Users,{ROOT_DN}'
    schema_admins = {
        'distinguishedName': [schema_admins_dn],
        'sAMAccountName': ['Schema Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-518')],
    }
    monkeypatch.setattr(
        'datadog_checks.active_directory.directory.MAX_FILTER_BYTES', len(nested_groups_filter(tier0_dn).encode())
    )
    fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[
                # Reaches Enterprise Admins through Tier0, which the Global Catalog returned.
                user_entry(1, JDOE_DN, primaryGroupID=[1105]),
                # Reaches it through Deep, which only the failed batch would have found.
                user_entry(2, BOSS_DN, memberOf=[deep_dn]),
                user_entry(3, f'CN=ops,{DOMAIN_DN}', memberOf=[ops_dn]),
                user_entry(4, f'CN=schema,{DOMAIN_DN}'),
            ],
            root_groups=[enterprise_admins, schema_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: [], schema_admins_dn: [{'objectGUID': [guid(4)]}]},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: [tier0, ops], schema_admins_dn: []},
            nested_groups={tier0_dn: [], ops_dn: RuntimeError('connection dropped')},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(2)]['is_privileged'] is False
    assert records[guid_str(3)]['privileged_groups'] == ['Enterprise Admins']
    assert records[guid_str(4)]['privileged_groups'] == ['Schema Admins']
    assert 'Cannot expand the groups nested in Enterprise Admins' in caplog.text


def test_unreachable_global_catalog_does_not_stop_the_crawl(aggregator, dd_run_check, fake_directory, clock, caplog):
    # The forest-root lookup is an extra: without a Global Catalog the rest of the snapshot must still be sent.
    fake_directory(FakeDirectory(root_dn=ROOT_DN, users=[user_entry(1, JDOE_DN)], gc_error=RuntimeError('no GC')))
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    assert [r.key for r in decode_resources(aggregator)] == [guid_str(1)]
    assert 'Cannot read the forest root privileged groups from the Global Catalog' in caplog.text


def test_failed_forest_root_nested_group_search_keeps_direct_members(
    aggregator, dd_run_check, fake_directory, clock, caplog
):
    # Direct Enterprise Admins members don't depend on the nested-group search, so its failure must not drop them.
    enterprise_admins = {
        'distinguishedName': [ENTERPRISE_ADMINS_DN],
        'sAMAccountName': ['Enterprise Admins'],
        'objectSid': [sid_to_bytes(f'{ROOT_SID}-519')],
    }
    fake_directory(
        FakeDirectory(
            root_dn=ROOT_DN,
            users=[user_entry(1, JDOE_DN)],
            root_groups=[enterprise_admins],
            gc_nested={ENTERPRISE_ADMINS_DN: [{'objectGUID': [guid(1)]}]},
            gc_nested_groups={ENTERPRISE_ADMINS_DN: RuntimeError('timeout')},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json)['privilege'] for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privileged_groups'] == ['Enterprise Admins']
    assert 'Cannot read the forest root privileged groups from the Global Catalog' in caplog.text


def filter_sids(ldap_filter: str) -> set[str]:
    escaped = re.findall(r'\(objectSid=((?:\\[0-9a-f]{2})+)\)', ldap_filter)
    return {sid_to_str(bytes.fromhex(value.replace('\\', ''))) for value in escaped}


@pytest.mark.parametrize(
    'ldap_filter, sids',
    [
        pytest.param(
            privileged_group_filter(DOMAIN_SID),
            {
                f'{DOMAIN_SID}-512',
                f'{DOMAIN_SID}-518',
                f'{DOMAIN_SID}-519',
                f'{DOMAIN_SID}-526',
                f'{DOMAIN_SID}-527',
                'S-1-5-32-544',
                'S-1-5-32-548',
                'S-1-5-32-549',
                'S-1-5-32-550',
                'S-1-5-32-551',
            },
            id='domain',
        ),
        pytest.param(
            forest_root_group_filter(ROOT_SID),
            {f'{ROOT_SID}-518', f'{ROOT_SID}-519', f'{ROOT_SID}-527'},
            id='forest_root',
        ),
    ],
)
def test_privileged_group_filters_match_well_known_sids(ldap_filter, sids):
    # The fake directory answers whatever filter the code builds, so only this pins which groups count as privileged.
    assert filter_sids(ldap_filter) == sids


def test_primary_group_counts_as_privileged_membership(aggregator, dd_run_check, fake_directory, clock):
    # AD keeps the primary group out of memberOf; making Domain Admins the primary group is a known way to hide it.
    domain_admins = {
        'distinguishedName': [DOMAIN_ADMINS_DN],
        'sAMAccountName': ['Domain Admins'],
        'objectSid': [sid_to_bytes(f'{DOMAIN_SID}-512')],
    }
    administrators = {
        'distinguishedName': [ADMINISTRATORS_DN],
        'sAMAccountName': ['Administrators'],
        'objectSid': [ADMINISTRATORS_SID_BYTES],
    }
    fake_directory(
        FakeDirectory(
            users=[user_entry(1, JDOE_DN, primaryGroupID=[512]), user_entry(2, BOSS_DN, primaryGroupID=[513])],
            groups=[domain_admins, administrators],
            nested_groups={ADMINISTRATORS_DN: [domain_admins]},
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json) for r in decode_resources(aggregator)}
    assert records[guid_str(1)]['privilege'] == {
        'is_privileged': True,
        'privileged_groups': ['Administrators', 'Domain Admins'],
        'admin_count': False,
    }
    assert records[guid_str(2)]['privilege']['is_privileged'] is False


def test_full_user_entries_are_streamed(aggregator, dd_run_check, fake_directory, clock):
    # Holding every full user entry at once reached 764 MiB at 200k users; each must be sent before the next is read.
    users = [user_entry(1, JDOE_DN, manager=[BOSS_DN]), user_entry(2, BOSS_DN)]

    class StreamingDirectory(FakeDirectory):
        def search(self, base_dn, ldap_filter, attributes, global_catalog=False):
            if ldap_filter == USER_FILTER and attributes == USER_ATTRIBUTES:
                self.searches.append(ldap_filter)
                return self._stream()
            return super().search(base_dn, ldap_filter, attributes, global_catalog)

        def _stream(self):
            for sent, entry in enumerate(users):
                assert len(decode_resources(aggregator)) == sent
                yield entry

    fake_directory(StreamingDirectory(users=users))
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    records = {r.key: json.loads(r.fields_json) for r in decode_resources(aggregator)}
    # The manager is listed after its report, so its ID must come from the first, light search.
    assert records[guid_str(1)]['organization']['manager_id'] == guid_str(2)


def test_unreadable_entry_is_skipped_without_stopping_the_snapshot(
    aggregator, dd_run_check, fake_directory, clock, caplog
):
    # An attribute hidden by an ACL must cost one record, not the rest of the snapshot, which would then expire.
    caplog.set_level(logging.DEBUG)
    unreadable = user_entry(1, JDOE_DN)
    del unreadable['userAccountControl']
    fake_directory(
        FakeDirectory(
            users=[unreadable, user_entry(2, BOSS_DN)],
            computers=[computer_entry(3, 'WEB1', objectSid=[]), computer_entry(4, 'WEB2')],
        )
    )
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    assert sorted(r.key for r in decode_resources(aggregator)) == sorted([guid_str(2), guid_str(4)])
    aggregator.assert_metric(
        'active_directory.directory.records', 1, tags=[DOMAIN_TAG, 'record_type:active_directory_user']
    )
    aggregator.assert_metric(
        'active_directory.directory.records', 1, tags=[DOMAIN_TAG, 'record_type:active_directory_computer']
    )
    # ACLs persist between crawls, so a warning per hidden object would flood agent.log every crawl.
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert [w for w in warnings if w.startswith('Skipped')] == [
        'Skipped 1 active_directory_user records the Agent account cannot fully read; '
        'enable debug logging to list them',
        'Skipped 1 active_directory_computer records the Agent account cannot fully read; '
        'enable debug logging to list them',
    ]
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any(m.startswith(f'Skipping active_directory_user {JDOE_DN}') for m in debug)
    assert any(m.startswith(f'Skipping active_directory_computer CN=WEB1,CN=Computers,{DOMAIN_DN}') for m in debug)


@pytest.mark.parametrize('record_type', ['users', 'computers'])
def test_entry_without_dn_is_skipped(aggregator, dd_run_check, fake_directory, clock, record_type):
    # Without a DN the rest of a large attribute can't be read, so the entry may hold partial values; never send it.
    entries = {
        'users': [user_entry(1, JDOE_DN, memberOf=['g1']), user_entry(2, BOSS_DN)],
        'computers': [computer_entry(1, 'WEB1'), computer_entry(2, 'WEB2')],
    }[record_type]
    del entries[0]['distinguishedName']
    fake_directory(FakeDirectory(**{record_type: entries}))
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    assert [r.key for r in decode_resources(aggregator)] == [guid_str(2)]


@pytest.mark.parametrize(
    'chan_size, users, warned',
    [
        pytest.param(None, 101, True, id='default_exceeded'),
        pytest.param(None, 100, False, id='default_not_exceeded'),
        # The Agent never uses fewer than its default of 100 slots, so a lower setting must not lower the threshold.
        pytest.param(2, 3, False, id='configured_below_default'),
        pytest.param(150, 151, True, id='configured_exceeded'),
        # Set through DD_GENRESOURCES_INPUT_CHAN_SIZE, the Agent returns the value as a string.
        pytest.param('150', 150, False, id='configured_as_string'),
    ],
)
def test_snapshot_larger_than_input_chan_size_is_reported(
    dd_run_check, datadog_agent, fake_directory, clock, chan_size, users, warned
):
    # The Agent drops records past genresources.input_chan_size, and the check can't see those drops.
    if chan_size is not None:
        datadog_agent._config['genresources.input_chan_size'] = chan_size
    fake_directory(FakeDirectory(users=[user_entry(n, f'CN=u{n},CN=Users,{DOMAIN_DN}') for n in range(1, users + 1)]))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}])
    dd_run_check(check)

    effective = max(int(chan_size or 0), 100)
    expected = (
        f'Sent {users} records, more than genresources.input_chan_size ({effective}); the Agent may drop '
        'some. Set genresources.input_chan_size in datadog.yaml above the number of users and computers.'
    )
    assert [w for w in check.get_warnings() if 'input_chan_size' in w] == ([expected] if warned else [])


def test_unreadable_pdc_role_owner_is_reported(aggregator, dd_run_check, fake_directory, clock, caplog):
    # Every DC would then skip collection, so it must be visible rather than look like the normal non-PDC case.
    directory = fake_directory(FakeDirectory(pdc=None, users=[user_entry(1, JDOE_DN)]))
    dd_run_check(ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}]))

    assert directory.searches == []
    aggregator.assert_metric('active_directory.directory.is_pdc_emulator', 0)
    assert 'Cannot read fSMORoleOwner' in caplog.text


def test_crawls_once_per_interval(aggregator, dd_run_check, fake_directory, clock):
    # Without min_collection_interval the Agent runs the check every 15s; the PDC must not be crawled each time.
    directory = fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)]))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}])

    dd_run_check(check)
    crawls_after_first_run = directory.searches.count(COMPUTER_FILTER)
    clock.return_value += 3599
    dd_run_check(check)
    assert directory.searches.count(COMPUTER_FILTER) == crawls_after_first_run == 1

    clock.return_value += 1
    dd_run_check(check)
    assert directory.searches.count(COMPUTER_FILTER) == 2


def test_scheduled_interval_is_not_gated_again(dd_run_check, fake_directory, clock):
    # With min_collection_interval set the Agent schedules each run; one starting a second early must still crawl.
    directory = fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)]))
    check = ActiveDirectoryDirectoryCheck(
        'active_directory', {}, [{'collect_directory': True, 'min_collection_interval': 3600}]
    )

    dd_run_check(check)
    clock.return_value += 3599
    dd_run_check(check)
    assert directory.searches.count(COMPUTER_FILTER) == 2


@pytest.mark.parametrize('interval', [pytest.param(0.5, id='sub_second'), pytest.param(0.001, id='near_zero')])
def test_sub_second_interval_is_raised_to_30_minutes(interval):
    # Truncating a sub-second interval to 0 would divide by zero and stop directory collection altogether.
    assert resolve_interval(interval) == (1800, 1800)


@pytest.mark.parametrize(
    'interval, period',
    [
        pytest.param(15, 1800, id='agent_default'),
        # The Agent still runs every 1799s, so the first run at least 1800s later is the second one.
        pytest.param(1799, 3598, id='just_below'),
        pytest.param(700, 2100, id='not_a_divisor'),
    ],
)
def test_interval_below_minimum_is_raised_to_30_minutes(
    aggregator, dd_run_check, fake_directory, clock, caplog, interval, period
):
    # Every crawl reads the whole directory from the PDC emulator; a short interval would load it continuously.
    # Records must outlive 3 real crawl periods, or a single failed crawl expires them all.
    directory = fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)]))
    check = ActiveDirectoryDirectoryCheck(
        'active_directory', {}, [{'collect_directory': True, 'min_collection_interval': interval}]
    )

    crawls = []
    start = clock.return_value
    # Run the check on the Agent's schedule, one run per configured interval.
    for run in range(2 * period // interval + 1):
        clock.return_value = start + run * interval
        dd_run_check(check)
        if directory.searches.count(COMPUTER_FILTER) > len(crawls):
            crawls.append(clock.return_value - start)

    assert 'below the minimum of 1800' in caplog.text
    assert crawls == [0, period, 2 * period]
    assert decode_resources(aggregator)[0].expire_at.seconds == start + 3 * period


def test_failed_crawl_is_retried_next_interval(dd_run_check, fake_directory, clock, mocker):
    # A failing crawl must surface as a check error, not be retried against the PDC on every 15s run, and be
    # retried once the interval has passed.
    directory = fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)]))
    search = mocker.patch.object(directory, 'search', side_effect=RuntimeError('LDAP unavailable'))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}])

    with pytest.raises(Exception, match='LDAP unavailable'):
        dd_run_check(check)
    # Runs between crawls must keep reporting the failure, or `agent status` shows a failing crawl as healthy.
    clock.return_value += 15
    with pytest.raises(Exception, match='Last directory crawl failed: LDAP unavailable'):
        dd_run_check(check)
    assert search.call_count == 1

    clock.return_value += 3600
    with pytest.raises(Exception, match='LDAP unavailable'):
        dd_run_check(check)
    assert search.call_count == 2

    search.side_effect = None
    search.return_value = iter([])
    clock.return_value += 3600
    dd_run_check(check)
    clock.return_value += 15
    dd_run_check(check)


def test_crawl_warnings_are_reported_until_the_next_crawl(dd_run_check, fake_directory, clock, caplog):
    # `agent status` only shows the last run's warnings, and most runs fall between crawls. Logging them again on each
    # of those runs would write them to agent.log about 240 times an hour.
    fake_directory(FakeDirectory(root_dn=ROOT_DN, users=[user_entry(1, JDOE_DN)], gc_error=RuntimeError('no GC')))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}])

    dd_run_check(check)
    first = check.get_warnings()
    clock.return_value += 15
    dd_run_check(check)

    assert any('Cannot read the forest root privileged groups' in w for w in first)
    assert check.get_warnings() == first
    assert caplog.text.count('Cannot read the forest root privileged groups') == 1


def test_crawl_metrics_are_resubmitted_until_the_next_crawl(aggregator, dd_run_check, fake_directory, clock):
    # One point per crawl leaves an hour-long gap, so a monitor on `is_pdc_emulator` over a shorter window sees no data.
    fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)], computers=[computer_entry(2, 'WEB1')]))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True, 'tags': ['team:x']}])
    dd_run_check(check)

    aggregator.reset()
    clock.return_value += 15
    dd_run_check(check)

    tags = ['team:x', DOMAIN_TAG]
    aggregator.assert_metric('active_directory.directory.is_pdc_emulator', 1, tags=tags, count=1)
    aggregator.assert_metric(
        'active_directory.directory.records', 1, tags=tags + ['record_type:active_directory_user'], count=1
    )
    aggregator.assert_metric(
        'active_directory.directory.records', 1, tags=tags + ['record_type:active_directory_computer'], count=1
    )
    assert decode_resources(aggregator) == []


def test_pdc_role_moving_moves_collection(aggregator, dd_run_check, fake_directory, clock):
    # After the PDC role is transferred, the old holder must stop sending and the new one start.
    directory = fake_directory(FakeDirectory(users=[user_entry(1, JDOE_DN)]))
    check = ActiveDirectoryDirectoryCheck('active_directory', {}, [{'collect_directory': True}])
    dd_run_check(check)
    assert len(decode_resources(aggregator)) == 1

    aggregator.reset()
    directory.pdc = DC2_SERVICE
    clock.return_value += 3600
    dd_run_check(check)
    assert decode_resources(aggregator) == []
    aggregator.assert_metric('active_directory.directory.is_pdc_emulator', 0)
