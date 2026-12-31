# Agent Check: IBM Db2

![default dashboard][1]

## Overview

This check monitors [IBM Db2][2] through the Datadog Agent.

**Minimum Agent version:** 6.11.0

## Setup

### Installation

The IBM Db2 check is included in the [Datadog Agent][3] package.

#### Dependencies

The [ibm_db][4] client library is required. To install it, ensure you have a working compiler and run:

##### Unix

```text
sudo -Hu dd-agent /opt/datadog-agent/embedded/bin/pip install ibm_db==3.2.6
```

Note: If you are on an Agent running Python 2, use `ibm_db==3.0.1` instead of `ibm_db==3.2.6`.

##### Windows

For Agent versions <= 6.11:

```text
"C:\Program Files\Datadog\Datadog Agent\embedded\python.exe" -m pip install ibm_db==3.0.1
```

For Agent versions >= 6.12 and < 7.0:

```text
"C:\Program Files\Datadog\Datadog Agent\embedded<PYTHON_MAJOR_VERSION>\python.exe" -m pip install ibm_db==3.0.1
```

For Agent versions >= 7.0 and < 7.58:

```text
"C:\Program Files\Datadog\Datadog Agent\embedded3\python.exe" -m pip install ibm_db==3.1.4
```

For Agent versions >= 7.58:

```text
"C:\Program Files\Datadog\Datadog Agent\embedded3\python.exe" -m pip install ibm_db==3.2.6
```

On Linux there may be need for XML functionality. If you encounter errors during
the build process, install `libxslt-dev` (or `libxslt-devel` for RPM).

#### Prepare IBM DB2

As a best practice, Datadog recommends creating the machine user with read-only access to limit the permissions granted to the Datadog Agent.

#### Enable monitoring

The IBM Db2 integration pulls data using the following table functions:
* `MON_GET_TABLESPACE`
* `MON_GET_TRANSACTION_LOG`
* `MON_GET_BUFFERPOOL`
* `MON_GET_DATABASE`
* `MON_GET_INSTANCE`

For more information about these table functions, see the [official IBM documentation][17].

To monitor a Db2 instance, create a Db2 user with either the `EXECUTE` permission on the above five table functions, or grant the Db2 user one of the following roles:
* `DATAACCESS` authority
* `DBADM` authority
* `SQLADM` authority

The standard check collects database resource counters and enables per-index metrics by default.
If the monitoring user lacks one of the authorities listed above, grant `EXECUTE` on
`MON_GET_INDEX`. The collector also needs access to `SYSCAT.INDEXES` for usage and
`SYSCAT.DATAPARTITIONS` for size estimates. Grant catalog access if the user lacks it:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_INDEX TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.INDEXES TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.DATAPARTITIONS TO USER <DATADOG_USER>;
```

Index size is estimated from the monitored index leaf pages and their table space page sizes.
The limit selects the largest estimates. When the size lookup fails, collection falls back
to index usage ordered by scan count.

Set `index_metrics.enabled: false` to disable index metrics. Set `index_metrics.limit` to adjust
the default limit of 1000 indexes.

Set `table_metrics.enabled: true` to collect per-table metrics. If the monitoring user lacks
one of the authorities listed above, grant `EXECUTE` on `MON_GET_TABLE`. Table size and row
count also need access to `SYSCAT.TABLES`. Grant catalog access if the user lacks it:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_TABLE TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.TABLES TO USER <DATADOG_USER>;
```

Table size estimates the bytes occupied by the logical pages the table monitor reports. The
estimate includes reported index, long, LOB, XML, and column data. The row count is the estimate
from the latest table statistics and is omitted until Db2 collects cardinality statistics.

Set `table_metrics.limit` to adjust the default limit of 300 tables.

To monitor the health of an instance, its associated databases, and database objects, enable the database system monitor switches for each of the objects you want to monitor:
* Statement
* Lock
* Tables
* Buffer pool

Switch to the instance master user and run these commands at the `db2` prompt:

```text
update dbm cfg using HEALTH_MON on
update dbm cfg using DFT_MON_STMT on
update dbm cfg using DFT_MON_LOCK on
update dbm cfg using DFT_MON_TABLE on
update dbm cfg using DFT_MON_BUFPOOL on
```

Next, run `get dbm cfg` and you should see the following:

```text
 Default database monitor switches
   Buffer pool                         (DFT_MON_BUFPOOL) = ON
   Lock                                   (DFT_MON_LOCK) = ON
   Sort                                   (DFT_MON_SORT) = OFF
   Statement                              (DFT_MON_STMT) = ON
   Table                                 (DFT_MON_TABLE) = ON
   Timestamp                         (DFT_MON_TIMESTAMP) = ON
   Unit of work                            (DFT_MON_UOW) = OFF
 Monitor health of instance and databases   (HEALTH_MON) = ON
```

### Configuration

<!-- xxx tabs xxx -->
<!-- xxx tab "Host" xxx -->

#### Host

To configure this check for an Agent running on a host:

##### Metric collection

1. Edit the `ibm_db2.d/conf.yaml` file, in the `conf.d/` folder at the root of your Agent's configuration directory to start collecting your `ibm_db2` performance data. See the [sample ibm_db2.d/conf.yaml][5] for all available configuration options.

2. [Restart the Agent][6].

##### Log collection

_Available for Agent versions >6.0_

1. Collecting logs is disabled by default in the Datadog Agent, enable it in your `datadog.yaml` file:

   ```yaml
   logs_enabled: true
   ```

2. Add this configuration block to your `ibm_db2.d/conf.yaml` file to start collecting your IBM Db2 logs:

   ```yaml
   logs:
     - type: file
       path: /home/db2inst1/sqllib/db2dump/db2diag.log
       source: ibm_db2
       service: db2sysc
       log_processing_rules:
         - type: multi_line
           name: new_log_start_with_date
           pattern: \d{4}\-(0?[1-9]|[12][0-9]|3[01])\-(0?[1-9]|1[012])
   ```

3. [Restart the Agent][6].

<!-- xxz tab xxx -->
<!-- xxx tab "Containerized" xxx -->

#### Containerized

For containerized environments, see the [Autodiscovery Integration Templates][7] for guidance on applying the parameters below.

##### Metric collection

| Parameter            | Value                                                                                                         |
| -------------------- | ------------------------------------------------------------------------------------------------------------- |
| `<INTEGRATION_NAME>` | `ibm_db2`                                                                                                     |
| `<INIT_CONFIG>`      | blank or `{}`                                                                                                 |
| `<INSTANCE_CONFIG>`  | `{"db": "<DB_NAME>", "username":"<USERNAME>", "password":"<PASSWORD>", "host":"%%host%%", "port":"%%port%%"}` |

##### Log collection

_Available for Agent versions >6.0_

Collecting logs is disabled by default in the Datadog Agent. To enable it, see [Kubernetes Log Collection][8].

| Parameter      | Value                                                                                                                                                                                                |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `<LOG_CONFIG>` | `{"source": "ibm_db2", "service": "<SERVICE_NAME>", "log_processing_rules": {"type":"multi_line","name":"new_log_start_with_date", "pattern":"\d{4}\-(0?[1-9]|[12][0-9]|3[01])\-(0?[1-9]|1[012])"}}` |

<!-- xxz tab xxx -->
<!-- xxz tabs xxx -->

### Database Monitoring

**Note**: Database Monitoring for IBM Db2 is in Preview. To request access, contact your Datadog account team.

Database Monitoring (`dbm: true`) collects query execution counts, elapsed time, CPU time,
rows read and returned, lock waits, and obfuscated SQL from each database's package cache.
Configure each database you want to monitor separately.

#### Schema collection

With `dbm: true`, schema collection is enabled by default. It requires **Db2 11.1.4.4
or later** and a **UTF-8 database (code page 1208)** for the built-in
[SQL/JSON functions][20]. On unsupported databases, the Agent logs the detected version
and code page once and skips schema collection. Metrics and other DBM features continue.
After upgrading Db2 or configuring a UTF-8 database, restart the Agent to retry.
Set `collect_schemas.enabled: false` to disable schema collection explicitly.

Set `collection_interval` in seconds. It accepts finite values greater than 0, including
fractions. Set `max_tables`, `max_columns`, and `max_query_duration` to whole numbers
greater than 0. If you leave a `collect_schemas` option blank, the Agent uses its default.
A blank filter option or an empty list applies no filter for that option. See the
[sample configuration][5] for all schema collection options.

#### Connect to a fixed server

Configure exactly one check instance for each database on each monitored server. The Agent
can run on the database server or remotely. Its connection must always reach the same
server, including after a failover:

- Set `host` and `port` to the server's direct address. Do not use a primary-following
  virtual IP, load balancer, or DNS name that switches between servers.
- Disable automatic client reroute for the Agent's IBM driver connections, as described below.
- Keep each server's host identity stable when its primary or standby role changes.
  Do not use a shared cluster identity for both servers.
- Do not configure another Agent or check instance to collect the same database on that server.

For example, one Agent monitoring two servers uses:

```yaml
instances:
  - db: appdb
    host: db2-a.example.com
    port: 50000
    username: datadog
    password: <PASSWORD>
    dbm: true

  - db: appdb
    host: db2-b.example.com
    port: 50000
    username: datadog
    password: <PASSWORD>
    dbm: true
```

If each server runs its own Agent, put only that server's entry in its configuration.
See the [sample configuration][5] for collection intervals, query timeouts, and other options.

#### Database permissions

Query metrics require `EXECUTE` permission on `SYSPROC.MON_GET_PKG_CACHE_STMT`, in
addition to the integration's monitoring permissions above. If the monitoring user does
not already have an authority that grants access, run this in each monitored database:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_PKG_CACHE_STMT TO USER <DATADOG_USER>;
```

Schema collection requires `SELECT` on the catalog objects below. If the monitoring user
lacks these privileges, for example on a database created with `RESTRICTIVE`, connect to
each monitored database with `ACCESSCTRL` or `SECADM` authority and grant access to these
objects:

```sql
GRANT SELECT ON TABLE SYSCAT.COLUMNS TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.DATAPARTITIONEXPRESSION TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.DATAPARTITIONS TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.INDEXCOLUSE TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.INDEXES TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.KEYCOLUSE TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.REFERENCES TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.SCHEMATA TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSCAT.TABLES TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE SYSIBM.SYSDUMMY1 TO USER <DATADOG_USER>;
```

On a `RESTRICTIVE` database, also grant the monitoring user `USAGE` on the applicable
workload and `EXECUTE` on the Db2 CLI packages used by its driver. For example, for the
default workload and the `NULLID.SYSSH200` package, run the following grants. See IBM's
[workload privileges][21] and [CLI packages][22] documentation.

```sql
GRANT USAGE ON WORKLOAD SYSDEFAULTUSERWORKLOAD TO USER <DATADOG_USER>;
GRANT EXECUTE ON PACKAGE NULLID.SYSSH200 TO USER <DATADOG_USER>;
```

#### Enable query activity collection

Query activity collection is opt-in during Preview. It observes in-flight statements independently of package-cache counters that query metrics use and uses the same normalized query signatures.

Snapshots include elapsed time, native execution identity, and available session context. Sampling can miss short statements. Repeated snapshots of a long-running statement describe the same execution. Elapsed time is how long the statement has run so far, not its total duration. The collection interval defaults to 10 seconds, with a minimum of 1 second.

```yaml
dbm: true
query_activity:
  enabled: true
  collection_interval: 10
```

In addition to the existing monitoring permissions, the connection needs `CONNECT` and permission to execute these routines in each monitored database:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_ACTIVITY TO USER <DATADOG_USER>;
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_CONNECTION TO USER <DATADOG_USER>;
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_APPLICATION_HANDLE TO USER <DATADOG_USER>;
```

Query activity also collects coordinator wait state, lock details, and blocker application
handles. Db2 may report only one of several holders of a lock. After that holder releases the
lock, a later sample can report a different holder while the query is still waiting.

The Agent can include an idle blocker's most recent obfuscated statement when it is still in the
package cache. Collecting this optional text requires `EXECUTE` on `SYSPROC.MON_GET_PKG_CACHE_STMT`
even when query metrics are disabled. See [Database permissions](#database-permissions) for the grant.

Wait and blocker collection supports single-member Db2 databases. Grant these additional
privileges to collect waits and blockers:

```sql
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_AGENT TO USER <DATADOG_USER>;
GRANT EXECUTE ON FUNCTION SYSPROC.MON_GET_APPL_LOCKWAIT TO USER <DATADOG_USER>;
```

If either privilege is missing, waits and blockers are disabled. Apply both grants above to
enable them. Base query activity continues, and the Agent retries wait and blocker collection
on the next sample after a five-minute cooldown.

Each collection reports up to 1,000 in-flight statements, oldest first, followed by idle
blockers. Statements longer than 16 KiB are truncated and marked `query_truncated: truncated`.
If either activity or lock waits exceed 1,000 rows, the Agent reports sampled query activity
and available coordinator events and omits lock details and blocker links for that sample.

#### Enable execution plan collection

Execution plan collection is opt-in for single-member Db2 LUW databases. It requires
Agent 7.86.0 or later, DBM, and query metrics.

The Agent samples the plans Db2 used for statements in the package cache and reports
the optimizer's estimated rows and costs. It attempts up to five explains per query metrics
run and skips plans that exceed its read or event size limits.

A cached section is eligible only if its execution count increases after the Agent first
observes it, so collection can miss queries that run only once.

```yaml
dbm: true
execution_plans:
  enabled: true
  explain_schema: DATADOG
```

Using a DBA account, create the explain tables in each monitored database. Then grant the
monitoring user permission to explain cached sections and read the resulting rows:

```sql
CALL SYSPROC.SYSINSTALLOBJECTS('EXPLAIN', 'C', CAST(NULL AS VARCHAR(128)), 'DATADOG');
GRANT EXECUTE ON PROCEDURE SYSPROC.EXPLAIN_FROM_SECTION TO USER <DATADOG_USER>;
-- Repeat for each table that SELECT TABNAME FROM SYSCAT.TABLES WHERE TABSCHEMA = 'DATADOG' returns:
GRANT INSERT ON TABLE DATADOG.<EXPLAIN_TABLE> TO USER <DATADOG_USER>;

-- Grant SELECT on the seven tables the Agent reads:
GRANT SELECT ON TABLE DATADOG.EXPLAIN_INSTANCE TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_STATEMENT TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_OPERATOR TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_STREAM TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_ARGUMENT TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_PREDICATE TO USER <DATADOG_USER>;
GRANT SELECT ON TABLE DATADOG.EXPLAIN_OBJECT TO USER <DATADOG_USER>;
```

Keep the existing query metrics permissions. Plan collection needs no privileges on
application tables. If you omit `explain_schema`, Db2 looks in the monitoring user's
schema and then in `SYSTOOLS`. The Agent rolls back each explain request after reading it.

The Agent collects plans only from primary databases. On a read-enabled HADR standby, or when
the explain tables are incompatible or required tables or permissions are missing, the Agent
logs a warning and retries after five minutes. Query metrics collection continues in the meantime.

#### Disable automatic client reroute

A direct address alone does not prevent the IBM driver from using an alternate server.
In the `db2dsdriver.cfg` used by the Agent's IBM CLI driver, disable automatic client
reroute (ACR) for each configured database, host, and port:

```xml
<configuration>
  <databases>
    <database name="appdb" host="db2-a.example.com" port="50000">
      <acr>
        <parameter name="enableAcr" value="false"/>
        <parameter name="enableAlternateServerListFirstConnect" value="false"/>
      </acr>
    </database>
    <database name="appdb" host="db2-b.example.com" port="50000">
      <acr>
        <parameter name="enableAcr" value="false"/>
        <parameter name="enableAlternateServerListFirstConnect" value="false"/>
      </acr>
    </database>
  </databases>
</configuration>
```

Apply these settings to the Agent's driver configuration, not your application's driver
configuration. Set `DB2DSDRIVER_CFG_PATH` in the Agent process environment to the absolute
path of this file, or use the driver's [default configuration location][19]. Restart the
Agent after changing it. See [IBM's client reroute configuration documentation][18] for details.

**Note**: If `enableAlternateServerListFirstConnect` is `true`, the driver can reroute even
when other ACR settings disable rerouting. Set both parameters to `false`.

#### High availability disaster recovery (HADR)

Use the same fixed-server configuration for an HADR pair. Each collector reports queries
executed on its own server; replication does not make a standby's query counters a copy
of the primary's counters. A readable standby can report its own read workload. A standby
without reads enabled cannot accept the SQL connections required for query metrics.

During takeover, the collectors stay on their configured servers. Workload moves to the
new primary, so Datadog reports those queries under the new primary's identity. The old
primary retains its identity and can report its subsequent read workload if it becomes a
readable standby. Connections can drop during the transition. Collection resumes when the
server accepts SQL connections again.

Query metrics use differences between cumulative package-cache counters. New cache entries
establish a baseline before reporting subsequent executions. The Agent can miss executions
of queries that leave the package cache between collections. Query metrics monitor query
workload only. They do not report replication lag or HADR health, and they do not identify
the current primary.

### Validation

[Run the Agent's status subcommand][9] and look for `ibm_db2` under the Checks section.

## Data Collected

### Metrics

See [metadata.csv][10] for a list of metrics provided by this integration.

### Events

- `ibm_db2.tablespace_state_change` is triggered whenever the state of a tablespace changes.

### Service Checks

See [service_checks.json][11] for a list of service checks provided by this integration.

## Troubleshooting

### CLI Driver SQL1531N error

If you encounter an issue that produces error logs like the following:

```
Unable to connect to Db2 (cataloged): SQLCODE=-1531
```

Then it's most likely caused by one of the following scenarios:
- The configuration (conf.yaml) is missing a host and port configuration
- The CLI Driver isn't able to locate the database due to the absence of `db2cli.ini` and `db2dsdriver.cfg`

The Agent requires the information in both of the above scenarios to determine where to properly connect to the database. To solve this issue, you can either include a host and port parameter for every instance of the `ibm_db2` check experiencing this issue. Alternatively, if you want to use the DSNs defined in either the `db2cli.ini` or `db2dsdriver.cfg` files, you can copy those files over to the `clidriver` directory that the Agent uses. Under normal circumstances, that directory is located at `/opt/datadog-agent/embedded/lib/python3.9/site-packages/clidriver/cfg` for Linux.

### Installing `ibm_db` client library offline

If you're in an air gapped environment, or on a restricted network where it's not possible to run `pip install ibm_db==x.y.z` where `x.y.z` is the version number, you can install `ibm_db` using the following method:


1. On a machine with network access, download the source tarballs for [the `ibm_db` library][14] and [the ODBC and CLI][16]. The ODBC and CLI are required to be downloaded separately because the `ibm_db` library requires them, but it cannot download them via `pip`. The following script installs the archive file for `ibm_db==x.y.z` on a Linux machine, where `x.y.z` is the version number:

   ```
   curl -Lo ibm_db.tar.gz https://github.com/ibmdb/python-ibmdb/archive/refs/tags/vx.y.z.tar.gz

   curl -Lo linuxx64_odbc_cli.tar.gz https://public.dhe.ibm.com/ibmdl/export/pub/software/data/db2/drivers/odbc_cli/linuxx64_odbc_cli.tar.gz
   ```

1. Transport the two files over to the restricted host, and then extract the archive.

   ```
   tar -xvf ibm_db.tar.gz

   tar -xvf linuxx64_odbc_cli.tar.gz
   ```

1. Set the `IBM_DB_HOME` environment variable to the location of where `/clidriver` was extracted from `linuxx64_odbc_cli.tar.gz`. This will prevent the `ibm_db` library from installing a new version of the ODBC and CLI since that would fail.

   ```
   export IBM_DB_HOME=/path/to/clidriver
   ```

1. Using the embedded [`pip`][15] on the Agent, install the `ibm_db` library locally. This library's files are contained within the extracted `python-ibmdb-x.y.z` from `ibm_db.tar.gz`.

   ```
   /opt/datadog-agent/embedded/bin/pip install --no-index --no-deps --no-build-isolation  /path/to/python-ibmdb-x.y.z/IBM_DB/ibm_db/
   ```

If you get the following error:

```
  error: subprocess-exited-with-error

  × Preparing metadata (pyproject.toml) did not run successfully.
  | exit code: 1
   -> [8 lines of output]
      Detected 64-bit Python
      Detected platform = linux, uname = x86_64
      Downloading https://public.dhe.ibm.com/ibmdl/export/pub/software/data/db2/drivers/odbc_cli/linuxx64_odbc_cli.tar.gz
       Downloading DSDriver from url =  https://public.dhe.ibm.com/ibmdl/export/pub/software/data/db2/drivers/odbc_cli/linuxx64_odbc_cli.tar.gz
      Pre-requisite check [which gcc] : Failed

      No Gcc installation detected.
      Please install gcc and continue with the installation of the ibm_db.
      [end of output]
```

You may need to install `gcc`.

Need help? Contact [Datadog support][12].

## Further Reading

Additional helpful documentation, links, and articles:

- [Monitor IBM DB2 with Datadog][13]

[1]: https://raw.githubusercontent.com/DataDog/integrations-core/master/ibm_db2/images/dashboard_overview.png
[2]: https://www.ibm.com/analytics/us/en/db2
[3]: /account/settings/agent/latest
[4]: https://github.com/ibmdb/python-ibmdb
[5]: https://github.com/DataDog/integrations-core/blob/master/ibm_db2/datadog_checks/ibm_db2/data/conf.yaml.example
[6]: https://docs.datadoghq.com/agent/guide/agent-commands/#start-stop-restart-the-agent
[7]: https://docs.datadoghq.com/agent/kubernetes/integrations/
[8]: https://docs.datadoghq.com/agent/kubernetes/log/
[9]: https://docs.datadoghq.com/agent/guide/agent-commands/#agent-status-and-information
[10]: https://github.com/DataDog/integrations-core/blob/master/ibm_db2/metadata.csv
[11]: https://github.com/DataDog/integrations-core/blob/master/ibm_db2/assets/service_checks.json
[12]: https://docs.datadoghq.com/help/
[13]: https://www.datadoghq.com/blog/monitor-db2-with-datadog
[14]: https://pypi.org/project/ibm-db/#files
[15]: https://docs.datadoghq.com/developers/guide/custom-python-package/?tab=linux
[16]: https://public.dhe.ibm.com/ibmdl/export/pub/software/data/db2/drivers/odbc_cli/
[17]: https://www.ibm.com/docs/en/db2oc?topic=views-monitor-procedures-functions

[18]: https://www.ibm.com/docs/en/db2/12.1.x?topic=njcshacd-configuration-db2-automatic-client-reroute-support-applications-other-than-java
[19]: https://www.ibm.com/docs/en/db2/12.1.x?topic=file-data-server-driver-configuration-location

[20]: https://www.ibm.com/docs/en/db2/11.5.x?topic=json-sql-access-documents
[21]: https://www.ibm.com/docs/en/db2/11.5.x?topic=privileges-usage-privilege-workloads
[22]: https://www.ibm.com/docs/en/db2/11.5.x?topic=environment-bind-files-package-names
