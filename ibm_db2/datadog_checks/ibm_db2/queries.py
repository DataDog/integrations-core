# (C) Datadog, Inc. 2019-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

# Monitor procedures and functions:
# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/c0053963.html
#
# Monitor views:
# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/c0061229.html
#
# Monitor element reference:
# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.admin.mon.doc/doc/r0001140.html


# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0060770.html
INSTANCE_TABLE_COLUMNS = ('total_connections',)
INSTANCE_TABLE = 'SELECT {} FROM TABLE(MON_GET_INSTANCE(-1))'.format(', '.join(INSTANCE_TABLE_COLUMNS))


# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0060769.html
DATABASE_RESOURCE_RATES = {
    'total_app_commits': 'transaction.commits',
    'total_app_rollbacks': 'transaction.rollbacks',
}

DATABASE_RESOURCE_COUNTS = {
    'total_sorts': 'sort.total',
    'sort_overflows': 'sort.overflows',
    'total_hash_joins': 'hash_join.total',
    'hash_join_overflows': 'hash_join.overflows',
    'lock_escals': 'lock.escalations',
    'total_cpu_time': 'cpu.time',
    'total_rqst_time': 'request.time',
    'total_wait_time': 'wait.time',
    'pool_read_time': 'io.pool_read_time',
    'pool_write_time': 'io.pool_write_time',
    'log_disk_wait_time': 'log.disk_wait_time',
}

DATABASE_TABLE_COLUMNS = (
    'appls_cur_cons',
    'appls_in_db2',
    'connections_top',
    'current timestamp AS current_time',
    'db_status',
    'deadlocks',
    'last_backup',
    'lock_list_in_use',
    'lock_timeouts',
    'lock_wait_time',
    'lock_waits',
    'num_locks_held',
    'num_locks_waiting',
    'rows_modified',
    'rows_read',
    'rows_returned',
    'total_cons',
)
DATABASE_TABLE = 'SELECT {} FROM TABLE(MON_GET_DATABASE(-1))'.format(', '.join(DATABASE_TABLE_COLUMNS))

DATABASE_RESOURCES = 'SELECT {} FROM TABLE(MON_GET_DATABASE(-1))'.format(
    ', '.join((*DATABASE_RESOURCE_RATES, *DATABASE_RESOURCE_COUNTS))
)


# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0053942.html
BUFFER_POOL_TABLE_COLUMNS = (
    'bp_name',
    'pool_async_col_lbp_pages_found',
    'pool_async_data_lbp_pages_found',
    'pool_async_index_lbp_pages_found',
    'pool_async_xda_lbp_pages_found',
    'pool_col_gbp_l_reads',
    'pool_col_gbp_p_reads',
    'pool_col_l_reads',
    'pool_col_lbp_pages_found',
    'pool_col_p_reads',
    'pool_data_gbp_l_reads',
    'pool_data_gbp_p_reads',
    'pool_data_l_reads',
    'pool_data_lbp_pages_found',
    'pool_data_p_reads',
    'pool_index_gbp_l_reads',
    'pool_index_gbp_p_reads',
    'pool_index_l_reads',
    'pool_index_lbp_pages_found',
    'pool_index_p_reads',
    'pool_temp_col_l_reads',
    'pool_temp_col_p_reads',
    'pool_temp_data_l_reads',
    'pool_temp_data_p_reads',
    'pool_temp_index_l_reads',
    'pool_temp_index_p_reads',
    'pool_temp_xda_l_reads',
    'pool_temp_xda_p_reads',
    'pool_xda_gbp_l_reads',
    'pool_xda_gbp_p_reads',
    'pool_xda_l_reads',
    'pool_xda_lbp_pages_found',
    'pool_xda_p_reads',
)
BUFFER_POOL_TABLE = 'SELECT {} FROM TABLE(MON_GET_BUFFERPOOL(NULL, -1))'.format(', '.join(BUFFER_POOL_TABLE_COLUMNS))


# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0053943.html
TABLE_SPACE_TABLE_COLUMNS = (
    'tbsp_name',
    'tbsp_page_size',
    'tbsp_state',
    'tbsp_total_pages',
    'tbsp_usable_pages',
    'tbsp_used_pages',
)
TABLE_SPACE_TABLE = 'SELECT {} FROM TABLE(MON_GET_TABLESPACE(NULL, -1))'.format(', '.join(TABLE_SPACE_TABLE_COLUMNS))


# https://www.ibm.com/support/knowledgecenter/SSEPGG_11.1.0/com.ibm.db2.luw.sql.rtn.doc/doc/r0059253.html
TRANSACTION_LOG_TABLE_COLUMNS = ('log_reads', 'log_writes', 'total_log_available', 'total_log_used')
TRANSACTION_LOG_TABLE = 'SELECT {} FROM TABLE(MON_GET_TRANSACTION_LOG(-1))'.format(
    ', '.join(TRANSACTION_LOG_TABLE_COLUMNS)
)


# Object metric queries that join the catalog use uncommitted read. Otherwise, a transaction with
# uncommitted DDL blocks them, and the whole check with them, until it ends.
INDEX_METRICS_TEMPLATE = """
WITH index_usage AS (
    SELECT m.TABSCHEMA AS table_schema, m.TABNAME AS table_name, i.INDSCHEMA AS index_schema, i.INDNAME AS index_name,
           SUM(m.INDEX_SCANS) AS scans, SUM(m.INDEX_ONLY_SCANS) AS only_scans, SUM(m.KEY_UPDATES) AS key_updates
           {size_column}
    FROM TABLE(SYSPROC.MON_GET_INDEX(NULL, NULL, -1)) m
    JOIN SYSCAT.INDEXES i ON i.TABSCHEMA = m.TABSCHEMA AND i.TABNAME = m.TABNAME AND i.IID = m.IID
    {size_joins}
    WHERE {schema_filter}
    GROUP BY m.TABSCHEMA, m.TABNAME, i.INDSCHEMA, i.INDNAME
)
SELECT * FROM index_usage
ORDER BY {size_order} scans DESC, index_schema, index_name
FETCH FIRST {limit} ROWS ONLY
WITH UR
"""

# Db2 shares the physical index object across indexes on ordinary tables. Leaf pages are
# reported per index. Partitioned indexes can have a different page size in each data partition.
INDEX_SIZE_COLUMN = """
, CASE WHEN COUNT(*) = COUNT(CASE WHEN m.NLEAF >= 0 THEN s.TBSP_PAGE_SIZE END)
       THEN SUM(m.NLEAF * BIGINT(s.TBSP_PAGE_SIZE)) END AS size
"""
INDEX_SIZE_JOINS = """
LEFT JOIN SYSCAT.DATAPARTITIONS p ON p.TABSCHEMA = m.TABSCHEMA AND p.TABNAME = m.TABNAME
                                 AND p.DATAPARTITIONID = m.DATA_PARTITION_ID
LEFT JOIN TABLE(SYSPROC.MON_GET_TABLESPACE(NULL, -1)) s
       ON s.TBSP_ID = COALESCE(NULLIF(p.INDEX_TBSPACEID, -1), p.TBSPACEID, i.TBSPACEID)
"""

INDEX_USAGE_AND_SIZE = INDEX_METRICS_TEMPLATE.format(
    schema_filter='{schema_filter}',
    limit='{limit}',
    size_column=INDEX_SIZE_COLUMN,
    size_joins=INDEX_SIZE_JOINS,
    size_order='CASE WHEN size IS NULL THEN 1 ELSE 0 END, size DESC,',
)
INDEX_USAGE = INDEX_METRICS_TEMPLATE.format(
    schema_filter='{schema_filter}', limit='{limit}', size_column='', size_joins='', size_order=''
)


TABLE_METRICS = """
SELECT m.TABSCHEMA AS table_schema, m.TABNAME AS table_name,
       SUM(m.ROWS_READ) AS rows_read, SUM(m.ROWS_INSERTED) AS rows_inserted, SUM(m.ROWS_UPDATED) AS rows_updated,
       SUM(m.ROWS_DELETED) AS rows_deleted, SUM(m.TABLE_SCANS) AS scans, SUM(m.OVERFLOW_ACCESSES) AS overflow_accesses
FROM TABLE(SYSPROC.MON_GET_TABLE(NULL, NULL, -1)) m
WHERE m.TAB_TYPE = 'USER_TABLE' AND {schema_filter}
GROUP BY m.TABSCHEMA, m.TABNAME
ORDER BY m.TABSCHEMA, m.TABNAME
FETCH FIRST {limit} ROWS ONLY
"""


TABLE_STORAGE = """
WITH spaces AS (
    SELECT TBSP_ID, BIGINT(TBSP_PAGE_SIZE) AS page_size
    FROM TABLE(SYSPROC.MON_GET_TABLESPACE(NULL, -1))
),
partition_storage AS (
    SELECT m.TABSCHEMA AS table_schema, m.TABNAME AS table_name, c.CARD AS row_count,
           (m.DATA_OBJECT_L_PAGES + COALESCE(m.COL_OBJECT_L_PAGES, 0)) * d.page_size +
           COALESCE(m.INDEX_OBJECT_L_PAGES, 0) * i.page_size +
           (COALESCE(m.LONG_OBJECT_L_PAGES, 0) + COALESCE(m.LOB_OBJECT_L_PAGES, 0) +
            COALESCE(m.XDA_OBJECT_L_PAGES, 0)) * l.page_size AS partition_bytes
    FROM TABLE(SYSPROC.MON_GET_TABLE(NULL, NULL, -1)) m
    LEFT JOIN SYSCAT.TABLES c ON c.TABSCHEMA = m.TABSCHEMA AND c.TABNAME = m.TABNAME
    LEFT JOIN spaces d ON d.TBSP_ID = m.TBSP_ID
    LEFT JOIN spaces i ON i.TBSP_ID = COALESCE(NULLIF(m.INDEX_TBSP_ID, -1), m.TBSP_ID)
    LEFT JOIN spaces l ON l.TBSP_ID = COALESCE(NULLIF(m.LONG_TBSP_ID, -1), m.TBSP_ID)
    WHERE m.TAB_TYPE = 'USER_TABLE' AND {schema_filter}
)
SELECT table_schema, table_name,
       CASE WHEN MAX(row_count) >= 0 THEN MAX(row_count) END AS row_count,
       CASE WHEN COUNT(*) = COUNT(partition_bytes) THEN SUM(partition_bytes) END AS size
FROM partition_storage
GROUP BY table_schema, table_name
ORDER BY table_schema, table_name
FETCH FIRST {limit} ROWS ONLY
WITH UR
"""
