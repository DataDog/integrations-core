# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
#
# Ported from datadog-unix-agent to integrations-core (Python 3, datadog_checks_base).
# Original: https://github.com/DataDog/datadog-unix-agent/tree/master/checks/bundled/lparstats

import os
import subprocess

from datadog_checks.base import AgentCheck


def _to_float(value: str) -> float | None:
    """Convert a lparstat output value to float.

    Returns None when lparstat prints '-', which it uses for statistics that do not
    apply to the LPAR (e.g. I/O memory pool fields on LPARs without I/O memory pools).
    Raises ValueError for other non-numeric values.
    """
    if value == '-':
        return None
    return float(value)


class LPARStats(AgentCheck):
    SERVICE_CHECK_NAME = 'lparstats.can_collect'

    MEMORY_METRICS_START_IDX = 1
    HYPERVISOR_METRICS_START_IDX = 4
    HYPERVISOR_METRICS = (
        'system.lpar.hypervisor.n_calls',
        'system.lpar.hypervisor.time.spent.total',
        'system.lpar.hypervisor.time.spent.hyp',
        'system.lpar.hypervisor.time.call.avg',
        'system.lpar.hypervisor.time.call.max',
    )
    MEMORY_ENTITLEMENTS_START_IDX = 4
    SPURR_PROCESSOR_UTILIZATION_START_IDX = 3
    DEFAULT_TIMEOUT = 5

    # 'not running as root' notice is logged once per check instance, not on every collection interval
    _sudo_warned = False

    def _run_cmd(self, cmd: list[str], sudo: bool = False, timeout: float | None = None) -> tuple[str, str, int]:
        """Run a command, optionally via sudo. Returns (stdout, stderr, returncode)."""
        if sudo:
            cmd = ['sudo'] + list(cmd)
        try:
            result = self.os.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            return (
                result.stdout.decode('utf-8', errors='replace'),
                result.stderr.decode('utf-8', errors='replace'),
                result.returncode,
            )
        except subprocess.TimeoutExpired:
            return '', 'timeout', -1
        except Exception as e:
            return '', str(e), -1

    def _lparstat_rows(
        self, cmd: list[str], start_idx: int, sudo: bool = False, timeout: float | None = None
    ) -> tuple[list[str], str, int]:
        """Run lparstat, filter blank lines, and return rows starting at start_idx."""
        output, stderr, rc = self._run_cmd(cmd, sudo=sudo, timeout=timeout)
        rows = [line for line in output.splitlines() if line][start_idx:]
        return rows, stderr, rc

    def check(self, instance: dict) -> None:
        sudo = instance.get('sudo', False)
        root = (hasattr(os, 'getuid') and os.getuid() == 0) or sudo
        if not root and not self._sudo_warned:
            self.log.info('Not running as root or sudo - entitlement and hypervisor metrics might be unavailable')
            self._sudo_warned = True

        timeout = self.DEFAULT_TIMEOUT
        any_failed = False

        if instance.get('memory_stats', True):
            if not self.collect_memory(instance.get('page_stats', True), sudo, timeout):
                any_failed = True
        if instance.get('memory_entitlements', True) and root:
            if not self.collect_memory_entitlements(sudo, timeout):
                any_failed = True
        if instance.get('hypervisor', True) and root:
            if not self.collect_hypervisor(sudo, timeout):
                any_failed = True
        if instance.get('spurr_utilization', True):
            if not self.collect_spurr(sudo, timeout):
                any_failed = True

        status = AgentCheck.CRITICAL if any_failed else AgentCheck.OK
        self.service_check(self.SERVICE_CHECK_NAME, status)

    def collect_memory(self, page_stats: bool = True, sudo: bool = False, timeout: float | None = None) -> bool:
        cmd = ['lparstat', '-m']
        if page_stats:
            cmd.append('-pw')
        cmd.extend(['1', '1'])

        stats, stderr, rc = self._lparstat_rows(cmd, self.MEMORY_METRICS_START_IDX, sudo=sudo, timeout=timeout)
        if rc != 0:
            self.log.warning('lparstat -m failed (rc=%d): %s', rc, stderr.strip())
            return False
        if len(stats) < 3:
            self.log.warning('lparstat -m output too short, skipping memory metrics')
            return False
        fields = stats[0].split()
        values = stats[2].split()
        for idx, field in enumerate(fields):
            if idx >= len(values):
                break
            try:
                m = _to_float(values[idx])
                if m is None:
                    continue
                if '%' in field:
                    field = field.replace('%', '')
                self.gauge(f'system.lpar.memory.{field}', m)
            except ValueError:
                self.log.info("unable to convert %s to float - skipping", field)
        return True

    def collect_hypervisor(self, sudo: bool = False, timeout: float | None = None) -> bool:
        cmd = ['lparstat', '-H', '1', '1']
        stats, stderr, rc = self._lparstat_rows(cmd, self.HYPERVISOR_METRICS_START_IDX, sudo=sudo, timeout=timeout)
        if rc != 0:
            self.log.warning('lparstat -H failed (rc=%d): %s', rc, stderr.strip())
            return False
        if len(stats) < 1:
            self.log.warning('lparstat -H output too short, skipping hypervisor metrics')
            return False
        for stat in stats:
            values = stat.split()
            if len(values) < 2:
                continue
            call_tag = f"call:{values[0]}"
            for idx, entry in enumerate(values[1:]):
                if idx >= len(self.HYPERVISOR_METRICS):
                    break
                try:
                    metric_value = _to_float(entry)
                    if metric_value is None:
                        continue
                    metric_name = self.HYPERVISOR_METRICS[idx]
                    self.gauge(metric_name, metric_value, tags=[call_tag])
                except ValueError:
                    self.log.info(
                        "unable to convert %s to float for %s - skipping",
                        self.HYPERVISOR_METRICS[idx],
                        call_tag,
                    )
        return True

    def collect_memory_entitlements(self, sudo: bool = False, timeout: float | None = None) -> bool:
        cmd = ['lparstat', '-m', '-eR', '1', '1']
        stats, stderr, rc = self._lparstat_rows(cmd, self.MEMORY_ENTITLEMENTS_START_IDX, sudo=sudo, timeout=timeout)
        if rc != 0:
            self.log.warning('lparstat -m -eR failed (rc=%d): %s', rc, stderr.strip())
            return False
        if len(stats) < 2:
            self.log.warning('lparstat -m -eR output too short, skipping entitlement metrics')
            return False
        fields = stats[0].split()[1:]
        for stat in stats[1:]:
            values = stat.split()
            if len(values) < 2:
                continue
            tag = f"iompn:{values[0]}"
            for idx, field in enumerate(fields):
                if idx + 1 >= len(values):
                    break
                try:
                    field = field.replace('%', '')
                    metric_name = f"system.lpar.memory.entitlement.{field}"
                    metric_value = _to_float(values[idx + 1])
                    if metric_value is None:
                        continue
                    self.gauge(metric_name, metric_value, tags=[tag])
                except ValueError:
                    self.log.info("unable to convert %s to float for %s - skipping", field, tag)
        return True

    def collect_spurr(self, sudo: bool = False, timeout: float | None = None) -> bool:
        cmd = ['lparstat', '-E', '1', '1']
        table, stderr, rc = self._lparstat_rows(
            cmd, self.SPURR_PROCESSOR_UTILIZATION_START_IDX, sudo=sudo, timeout=timeout
        )
        if rc != 0:
            self.log.warning('lparstat -E failed (rc=%d): %s', rc, stderr.strip())
            return False
        if len(table) < 3:
            self.log.warning('lparstat -E output too short, skipping SPURR metrics')
            return False
        fields = table[0].split()
        stats = table[2].split()
        try:
            norm_start = fields.index('freq') + 1
        except ValueError:
            self.log.warning('lparstat -E output missing freq column; falling back to midpoint split')
            norm_start = len(fields) // 2 + 1
        metrics = {}
        total = 0
        total_norm = 0
        metric_tpl = "system.lpar.spurr.{}"
        for idx, field in enumerate(fields):
            if idx >= len(stats):
                break
            metric = metric_tpl.format(field)
            if idx >= norm_start:
                metric = f"{metric}.norm"
            try:
                value = _to_float(stats[idx])
                if value is None:
                    continue
                metrics[metric] = value
            except ValueError:
                # freq field (e.g. "3.5GHz[100%]") is expected to fail
                self.log.debug("unable to convert %s (%s) to float - skipping", field, stats[idx])
                continue
            if 'norm' in metric:
                total_norm += metrics[metric]
            else:
                total += metrics[metric]

        for metric, val in metrics.items():
            self.gauge(metric, val)
            if 'norm' in metric:
                denom = total_norm
            else:
                denom = total
            if denom > 0:
                self.gauge(f"{metric}.pct", val / denom)
        return True
