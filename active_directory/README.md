# Active Directory Integration

## Overview

Get metrics from Microsoft Active Directory to visualize and monitor its performances.

The integration can also collect Active Directory user and computer records for User and Entity Behavior Analytics (UEBA). See [Directory collection](#directory-collection).

**Minimum Agent version:** 6.0.0

## Setup

### Installation

The Agent's Active Directory check is included in the [Datadog Agent][1] package, so you don't need to install anything else on your servers.

If installing the Datadog Agent on a domain environment, see [the installation requirements for the Agent][2]

### Configuration

#### Metric collection

1. Edit the `active_directory.d/conf.yaml` file, in the `conf.d/` folder at the root of your [Agent's configuration directory][3] to start collecting your Active Directory performance data. The default setup should already collect metrics for the localhost. See the [sample active_directory.d/conf.yaml][4] for all available configuration options.

2. [Restart the Agent][5]

**Note**: Use version 4.4.0 or later of this check to collect the latest metrics.

#### Directory collection

Directory collection sends Active Directory user and computer records to Datadog. Security detections use these records for identity context, such as privileged group membership, account state, and service accounts. Directory collection is disabled by default.

**Note**: Use version 5.0.0 or later of this check (Agent 7.88 or later) for directory collection. Earlier versions ignore `collect_directory` and collect performance metrics for the instance instead.

1. On every domain controller, add an instance with `collect_directory: true` to the `active_directory.d/conf.yaml` file, alongside the instance that collects performance metrics. Only the domain controller that holds the primary domain controller (PDC) emulator role reads the directory, so each domain is collected once.

   Example configuration:

   ```yaml
   instances:
     - {}
     - collect_directory: true
       min_collection_interval: 3600
   ```

   The check reads the whole directory once per `min_collection_interval`, in seconds. The minimum is 1800.

2. On every domain controller, set `genresources.input_chan_size` in the [Agent's main configuration file][12] to a value greater than the total number of users and computers in the directory. With the default of 100, the Agent drops records from larger directories and logs `event platform forwarder pipeline channel is full for eventType=genresources`.

   ```yaml
   genresources:
     input_chan_size: 10000
   ```

3. [Restart the Agent][5].

Directory collection has the following access requirements:

- **No credentials**: The check uses the Agent's own Windows account, so you don't need to configure a username or password.
- **Read access**: The Agent account needs read access to user, computer, and group objects. On a domain controller, the Agent runs as a domain account, which has this access by default. Administrative rights are not required. For details, see [the installation requirements for the Agent][2].
- **Hidden attributes**: If an access control list (ACL) hides an attribute that the check needs, the check skips the record. Each crawl logs one warning with the number of skipped records, and debug logging lists them. The check never reads secrets such as password hashes.
- **Hidden groups**: If an ACL hides the distinguished name of a group nested in a privileged group of the domain, the check still finds that group's members, with an extra search across the domain on each crawl. This fallback doesn't apply to Enterprise Admins and Schema Admins, which the check reads from the forest root domain. If an ACL hides the nested group itself or its `objectCategory`, its members are not marked privileged.

#### Service checks
Datadog recommends enabling the [Windows Services][10] integration to also monitor the state of the Active Directory services.

Example configuration:
```yaml
instances:
  - services:
    - ntds
    - netlogon
    - dhcp
    - dfsr
    - adws
    - kdc
```

**Note:** The Datadog Agent might not have access to all the services (e.g. NTDS). See [Service permissions][11] for more information to grant access.

### Validation

[Run the Agent's status subcommand][7] and look for `active_directory` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][8] for a list of metrics provided by this integration.

The integration collects metrics from the following Windows performance objects:

- **NTDS**: Core Active Directory metrics including replication, LDAP operations, and directory service threads
- **Netlogon**: Authentication performance metrics including semaphore statistics for monitoring authentication bottlenecks
- **Security System-Wide Statistics**: Authentication protocol usage metrics (NTLM vs Kerberos)
- **DHCP Server**: DHCP failover and binding update metrics (when DHCP Server role is installed)
- **DFS Replicated Folders**: DFS replication health, conflicts, and staging metrics (when DFSR role is installed)
  - Note: Metrics are tagged with `instance` containing the DFS replication group name

#### Netlogon Metrics

The Netlogon metrics help monitor authentication performance and identify bottlenecks in domain controller authentication processing:

- `active_directory.netlogon.semaphore_waiters`: Number of threads waiting for the authentication semaphore
- `active_directory.netlogon.semaphore_holders`: Number of threads currently holding the semaphore
- `active_directory.netlogon.semaphore_acquires`: Total number of semaphore acquisitions
- `active_directory.netlogon.semaphore_timeouts`: Number of timeouts waiting for the semaphore
- `active_directory.netlogon.semaphore_hold_time`: Average time (in seconds) the semaphore is held

These metrics are particularly useful for monitoring authentication load from network access control (NAC) devices, Wi-Fi authentication, and other authentication-heavy scenarios.

##### Use Cases

The Netlogon and Security metrics help address several monitoring scenarios:

- **Monitor authentication bottlenecks**: Identify when authentication requests are queuing up, particularly from Cisco ISE NAC devices or high-volume Wi-Fi authentication
- **Track authentication processing times**: Use `semaphore_hold_time` to determine if authentication is taking too long
- **Identify MaxConcurrentApi tuning needs**: High `semaphore_waiters` values indicate the need to adjust the MaxConcurrentApi registry setting
- **Monitor authentication protocol usage**: Track the ratio of NTLM vs Kerberos authentications to ensure proper protocol usage
- **Detect authentication timeouts and failures**: Rising `semaphore_timeouts` indicate authentication infrastructure issues

### Active Directory records

When [directory collection](#directory-collection) is enabled, the integration sends a record for each user and computer in the domain. User and Entity Behavior Analytics (UEBA) uses these records to compare activity with a baseline for each user or machine and detect risky behavior, such as a compromised account, lateral movement, or data exfiltration.

- **Users** (`active_directory_user`): account and logon names, security ID, UPN, email, employee ID, names, domain and its security ID, organizational unit, account state (enabled, locked, expiry, password and pre-authentication flags), creation, last logon and password change dates, group memberships, privileged groups, service accounts, and department, title, office, and manager.
- **Computers** (`active_directory_computer`): account and computer names, security ID, hostname, domain and its security ID, organizational unit, role (domain controller or member), creation and last logon dates, operating system, and delegation settings.

Each crawl sends every record again. A record that is not sent for three crawl intervals expires, which is how deleted objects drop out.

### Events

The Active Directory check does not include any events.

## Troubleshooting

Need help? Contact [Datadog support][9].

[1]: /account/settings/agent/latest
[2]: https://docs.datadoghq.com/agent/faq/windows-agent-ddagent-user/#installation-in-a-domain-environment
[3]: https://docs.datadoghq.com/agent/guide/agent-configuration-files/#agent-configuration-directory
[4]: https://github.com/DataDog/integrations-core/blob/master/active_directory/datadog_checks/active_directory/data/conf.yaml.example
[5]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-and-restart-the-agent
[7]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[8]: https://github.com/DataDog/integrations-core/blob/master/active_directory/metadata.csv
[9]: https://docs.datadoghq.com/help/
[10]: https://docs.datadoghq.com/integrations/windows-service/
[11]: https://docs.datadoghq.com/integrations/windows-service/#service-permissions
[12]: https://docs.datadoghq.com/agent/guide/agent-configuration-files/#main-configuration-file