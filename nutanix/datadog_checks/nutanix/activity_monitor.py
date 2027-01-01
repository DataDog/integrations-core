# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from datadog_checks.base.utils.http_exceptions import HTTPClientStatusError
from datadog_checks.base.utils.time import get_current_datetime, get_timestamp
from datadog_checks.nutanix.resource_filters import should_collect_activity, should_collect_resource

if TYPE_CHECKING:
    from datadog_checks.nutanix.check import NutanixCheck


SEVERITY_TO_ALERT_TYPE = {"CRITICAL": "error", "WARNING": "warning", "INFO": "info"}

# SUSPENDED gets no age: Prism Central suspends tasks on its own and no status tag could filter them from monitors.
AGED_TASK_STATUSES = ("QUEUED", "RUNNING", "CANCELING")
# SUSPENDED is still listed so a resume shows up as a status change, not as a new task with a stale lastUpdatedTime.
NON_TERMINAL_TASK_STATUSES = (*AGED_TASK_STATUSES, "SUSPENDED")
# Prism Central rejects bare string literals for enum fields (HTTP 400); the type-qualified form is required.
NON_TERMINAL_TASK_FILTER = " or ".join(f"status eq Prism.Config.TaskStatus'{s}'" for s in NON_TERMINAL_TASK_STATUSES)
TASK_AGE_CACHE_KEY = "pending_task_ages"

# Task fields rendered as "<label>: <value>" lines in the task event message, in this order.
TASK_DETAIL_FIELDS = (
    ("extId", "Task ID"),
    ("createdTime", "Created"),
    ("startedTime", "Started"),
    ("completedTime", "Completed"),
    ("lastUpdatedTime", "Last updated"),
)


class _SafeDict(dict):
    """Dict that returns missing keys as template placeholders for safe string formatting."""

    def __missing__(self, key):
        return "{" + key + "}"


class ActivityMonitor:
    def __init__(self, check: NutanixCheck):
        self.check = check
        self._pc_label = f"PC:{self.check.pc_ip}:{self.check.pc_port}"
        self.last_event_collection_time = self.check.read_persistent_cache("last_event_collection_time")
        self.last_task_collection_time = self.check.read_persistent_cache("last_task_collection_time")
        self.last_audit_collection_time = self.check.read_persistent_cache("last_audit_collection_time")
        # In-memory caches: id -> raw item (reset each check run)
        self.events: dict[str, dict] = {}
        self.audits: dict[str, dict] = {}
        self.tasks: dict[str, dict] = {}
        # Entity counters
        self.events_count = 0
        self.tasks_count = 0
        self.audits_count = 0
        self.alerts_count = 0

        # extId -> last-seen alert dict; reconciled each cycle against the unresolved-alerts API.
        self._open_alerts: dict[str, dict] = {}
        # Per-cycle dedup for _get_alert; reset each run so it doesn't grow unbounded.
        self._alert_fetch_cache: dict[str, dict] = {}

        # extId -> {"fingerprint", "last_change", "tags", "emitted"} for non-terminal tasks, persisted across restarts.
        self._pending_tasks: dict[str, dict] = self._load_pending_tasks()
        # Flipped off for the check's lifetime if Prism Central rejects the merged task filter.
        self._task_age_supported = True
        # extId -> clusters resolved from affected VMs in earlier runs, kept while the task is pending.
        self._task_clusters: dict[str, list[str]] = {}

    def reset_state(self) -> None:
        """Reset in-memory caches and counters for a new collection run."""
        self.events = {}
        self.audits = {}
        self.tasks = {}
        self._alert_fetch_cache = {}
        self.events_count = 0
        self.tasks_count = 0
        self.audits_count = 0
        self.alerts_count = 0

    def _collect(
        self,
        activity_kind: str,
        list_fn: Callable[[str], list[dict]],
        process_fn: Callable[[dict], None],
        time_field: str,
        cache_key: str,
        pre_filter_fn: Callable[[list[dict]], list[dict]] | None = None,
    ) -> int:
        """Collect activity items of a given kind from Nutanix Prism Central."""
        last_time = getattr(self, cache_key)
        start_time = last_time
        if not start_time:
            now = get_current_datetime()
            start_time = (
                (now - timedelta(seconds=self.check.config.min_collection_interval)).isoformat().replace("+00:00", "Z")
            )

        self.check.log.debug("[%s] Collecting %ss since: %s", self._pc_label, activity_kind, start_time)

        items = list_fn(start_time)
        if not items:
            self.check.log.debug("[%s] No %ss found", self._pc_label, activity_kind)
            return 0

        self.check.log.debug("[%s] Fetched %d %ss from API", self._pc_label, len(items), activity_kind)

        items = self._filter_after_time(items, last_time, time_field)
        if not items:
            self.check.log.debug("[%s] No new %ss after filtering", self._pc_label, activity_kind)
            return 0

        # Advance past all fetched items before applying resource filters
        most_recent_time_str = self._find_max_timestamp(items, time_field)

        if pre_filter_fn:
            items = pre_filter_fn(items)

        items = [i for i in items if self._should_collect_activity_item(i, activity_kind)]

        # Cache collected items by ID
        cache = getattr(self, f"{activity_kind}s")
        for item in items:
            if ext_id := item.get("extId"):
                cache[ext_id] = item

        self.check.log.debug(
            "[%s] Processing %d %ss after filtering",
            self._pc_label,
            len(items),
            activity_kind,
        )

        for item in items:
            process_fn(item)

        if most_recent_time_str:
            setattr(self, cache_key, most_recent_time_str)
            self.check.write_persistent_cache(cache_key, most_recent_time_str)
            self.check.log.debug(
                "[%s] Updated %s to: %s",
                self._pc_label,
                cache_key,
                most_recent_time_str,
            )

        return len(items)

    def _safe_collect(self, activity_kind: str, collect_fn: Callable[[], int]) -> int:
        """Run a collection function with standard error handling."""
        try:
            return collect_fn()
        except HTTPClientStatusError as e:
            self.check.log.error(
                "[%s] Failed to collect %ss: HTTP %s",
                self._pc_label,
                activity_kind,
                e.response.status_code if e.response else "error",
            )
            return 0
        except Exception:
            self.check.log.exception(
                "[%s] Unexpected error collecting %ss",
                self._pc_label,
                activity_kind,
            )
            return 0

    def collect_events(self) -> None:
        self.events_count = self._safe_collect(
            "event",
            lambda: self._collect(
                activity_kind="event",
                list_fn=lambda t: self._list_activity("api/monitoring/v4.0/serviceability/events", "creationTime", t),
                process_fn=self._process_event,
                time_field="creationTime",
                cache_key="last_event_collection_time",
            ),
        )

    def collect_tasks(self) -> None:
        pending_tasks: list[dict] | None = None

        def _list_tasks(start_time: str) -> list[dict]:
            nonlocal pending_tasks
            if not self._task_age_supported:
                return self._list_activity("api/prism/v4.0/config/tasks", "createdTime", start_time)
            try:
                tasks = self._list_activity(
                    "api/prism/v4.0/config/tasks", "createdTime", start_time, extra_filter=NON_TERMINAL_TASK_FILTER
                )
            except HTTPClientStatusError as e:
                if e.response is None or e.response.status_code != 400:
                    raise
                self.check.log.warning(
                    "[%s] Prism Central rejected the task filter used for task age metrics; "
                    "falling back to task events only. Error: %s",
                    self._pc_label,
                    e,
                )
                self._task_age_supported = False
                # Close reported series so stuck-task monitors recover instead of holding the last age.
                self._update_task_ages([])
                return self._list_activity("api/prism/v4.0/config/tasks", "createdTime", start_time)

            pending_tasks = [t for t in tasks if t.get("status") in NON_TERMINAL_TASK_STATUSES]
            # Keep task events identical to the unmerged query, including on the first run when there is no cursor.
            return self._filter_after_time(tasks, start_time, "createdTime")

        self.tasks_count = self._safe_collect(
            "task",
            lambda: self._collect(
                activity_kind="task",
                list_fn=_list_tasks,
                process_fn=self._process_task,
                time_field="createdTime",
                cache_key="last_task_collection_time",
                pre_filter_fn=self._filter_subtasks,
            ),
        )

        if pending_tasks is not None:
            self._update_task_ages(pending_tasks)
            pending_ids = {t.get("extId") for t in pending_tasks}
            self._task_clusters = {k: v for k, v in self._task_clusters.items() if k in pending_ids}
        elif self._task_age_supported:
            # The task request failed: keep per-task monitors fed instead of going silent.
            self._reemit_task_ages()
        else:
            self._task_clusters = {}

    def _filter_subtasks(self, tasks: list[dict]) -> list[dict]:
        if not self.check.config.collect_subtasks:
            return [t for t in tasks if not t.get("parentTask")]
        return tasks

    def _update_task_ages(self, pending_tasks: list[dict]) -> None:
        """Emit nutanix.task.age for each non-terminal task and close series of tasks that left that set.

        Age is measured from the last status or progress change we observed on the task or any of its unfinished
        subtasks: Prism Central can leave a parent untouched while its subtasks progress. lastUpdatedTime only seeds
        the first sight of a task; Prism Central can re-touch it without progress, as it does on open alerts.
        Subtasks always feed their parent, even when `collect_subtasks` is off. Suspended tasks are tracked without
        being emitted, so their resume resets the age; suspended subtasks do not feed their parent.
        """
        now = get_timestamp(get_current_datetime())
        min_age = self.check.config.min_task_age_seconds or 0
        children: dict[str, list[dict]] = {}
        for task in pending_tasks:
            if task.get("status") not in AGED_TASK_STATUSES:
                continue
            if parent_id := (task.get("parentTask") or {}).get("extId"):
                children.setdefault(parent_id, []).append(task)

        # Without cluster names (discovery failed this run), tracked tasks keep their last tags and filter decision.
        clusters_known = bool(self.check.cluster_names)
        tracked: dict[str, dict] = {}
        for task in self._filter_subtasks(pending_tasks):
            ext_id = task.get("extId")
            if not ext_id:
                continue
            previous = self._pending_tasks.get(ext_id)
            keep_tags = previous is not None and not clusters_known
            # Task-property filters only scope task events; age follows the cluster, host and VM filters.
            if not keep_tags and not self._item_resources_in_scope(task, "task"):
                continue
            family = [task, *self._task_descendants(ext_id, children)]
            fingerprint = sorted(
                ([t.get("extId"), t.get("status"), t.get("progressPercentage")] for t in family),
                key=lambda f: str(f[0]),
            )
            tags = previous["tags"] if keep_tags else self._build_task_age_tags(task)
            # A running task's clusters do not change: a failed VM lookup or listing must not drop any cluster tag.
            if previous is not None and self._has_cluster_tag(previous["tags"]):
                tags = previous["tags"] + [t for t in tags if t not in previous["tags"]]
            if previous is None:
                seen = [self._parse_timestamp_or_none(t.get("lastUpdatedTime") or t.get("createdTime")) for t in family]
                last_change = max((ts for ts in seen if ts is not None), default=now)
            elif previous["fingerprint"] != fingerprint:
                last_change = now
            else:
                last_change = previous["last_change"]
            # Clamp: Agent and Prism Central clocks may disagree.
            age = max(0.0, now - last_change)
            emitted = task.get("status") in AGED_TASK_STATUSES and age >= min_age
            # Entries written before the minimum age option existed were always emitted.
            if previous is not None and previous.get("emitted", True) and (not emitted or previous["tags"] != tags):
                self.check.gauge("task.age", 0, tags=previous["tags"])
            if emitted:
                self.check.gauge("task.age", age, tags=tags)
            tracked[ext_id] = {"fingerprint": fingerprint, "last_change": last_change, "tags": tags, "emitted": emitted}

        for ext_id in self._pending_tasks.keys() - tracked.keys():
            entry = self._pending_tasks[ext_id]
            if entry.get("emitted", True):
                self.check.gauge("task.age", 0, tags=entry["tags"])

        if tracked != self._pending_tasks:
            self._pending_tasks = tracked
            self._save_pending_tasks()

    @staticmethod
    def _has_cluster_tag(tags: list[str]) -> bool:
        return any(tag.startswith("ntnx_cluster_name:") for tag in tags)

    @staticmethod
    def _task_descendants(ext_id: str, children: dict[str, list[dict]]) -> list[dict]:
        found: list[dict] = []
        seen = {ext_id}
        stack = [ext_id]
        while stack:
            for child in children.get(stack.pop(), []):
                child_id = child.get("extId")
                if child_id in seen:
                    continue
                seen.add(child_id)
                found.append(child)
                stack.append(child_id)
        return found

    def _reemit_task_ages(self) -> None:
        now = get_timestamp(get_current_datetime())
        for entry in self._pending_tasks.values():
            if entry.get("emitted", True):
                self.check.gauge("task.age", max(0.0, now - entry["last_change"]), tags=entry["tags"])

    def _build_task_age_tags(self, task: dict) -> list[str]:
        # No status tag: the series must survive status changes, and the closing 0 is sent once the
        # task is no longer returned, when its final status is unknown.
        tags = self.check.base_tags.copy()
        tags.append(f"ntnx_task_id:{task.get('extId')}")
        if operation := task.get("operation"):
            tags.append(f"ntnx_task_operation:{operation}")
        for cluster_id in self._task_cluster_ids(task):
            self._add_cluster_name_tag(tags, cluster_id)
        return tags

    def _task_cluster_ids(self, task: dict) -> list[str]:
        """Return the task's clusters, falling back to the clusters of its affected VMs.

        Prism Central can leave clusterExtIds empty until a task finishes.
        """
        if cluster_ids := task.get("clusterExtIds"):
            return cluster_ids
        # VMs missing from this run's listing (hostless or filtered VMs without batch_vm_collection, failed
        # listings) resolve only with resolve_unknown_vm_clusters.
        resolved: list[str] = []
        for entity in task.get("entitiesAffected") or []:
            if entity.get("rel") != "vmm:ahv:config:vm":
                continue
            cluster_id = self.check.infrastructure_monitor.get_vm_cluster_id(entity.get("extId"))
            if cluster_id and cluster_id not in resolved:
                resolved.append(cluster_id)
        # A running task's clusters do not change: a failed VM lookup or listing must not hide one, or the
        # task would lose its tag or flip in and out of cluster resource_filters.
        if not (ext_id := task.get("extId")):
            return resolved
        known = self._task_clusters.get(ext_id, [])
        merged = known + [c for c in resolved if c not in known]
        if merged:
            self._task_clusters[ext_id] = merged
        return merged

    def _load_pending_tasks(self) -> dict[str, dict]:
        # Task age state is best-effort: an unreadable cache (e.g. wrong file ownership) must not fail the check.
        try:
            raw = self.check.read_persistent_cache(TASK_AGE_CACHE_KEY)
        except Exception as e:
            self.check.log.warning("[%s] Could not read task age cache, starting empty: %s", self._pc_label, e)
            return {}
        if not raw:
            return {}
        try:
            state = json.loads(raw)
        except ValueError:
            self.check.log.warning("[%s] Ignoring unreadable task age cache.", self._pc_label)
            return {}
        if not isinstance(state, dict):
            self.check.log.warning("[%s] Ignoring malformed task age cache.", self._pc_label)
            return {}
        return state

    def _save_pending_tasks(self) -> None:
        try:
            self.check.write_persistent_cache(TASK_AGE_CACHE_KEY, json.dumps(self._pending_tasks))
        except Exception as e:
            self.check.log.warning("[%s] Could not write task age cache: %s", self._pc_label, e)

    def _parse_timestamp_or_none(self, timestamp_str: str | None) -> float | None:
        if not timestamp_str:
            return None
        dt = self._parse_iso(timestamp_str)
        return get_timestamp(dt) if dt else None

    def collect_audits(self) -> None:
        self.audits_count = self._safe_collect(
            "audit",
            lambda: self._collect(
                activity_kind="audit",
                list_fn=lambda t: self._list_activity("api/monitoring/v4.0/serviceability/audits", "creationTime", t),
                process_fn=self._process_audit,
                time_field="creationTime",
                cache_key="last_audit_collection_time",
            ),
        )

    def collect_alerts(self) -> None:
        self.alerts_count = self._safe_collect("alert", self._reconcile_alerts)

    @staticmethod
    def _alert_state(alert: dict) -> str:
        return "acknowledged" if alert.get("isAcknowledged") else "open"

    def _submit_state_metric(self, alert: dict, state: str, value: int) -> None:
        """Submit nutanix.alert.<state>=<value> (state encoded in metric name, not tag)."""
        self.check.gauge(f"alert.{state}", value, tags=self._build_alert_tags(alert))

    def _submit_alert_age(self, alert: dict) -> None:
        """Submit nutanix.alert.age: seconds since the alert was created.

        lastUpdatedTime is not a fallback: Prism Central re-touches it on open alerts, which would reset the age.
        """
        created = self._parse_timestamp_or_none(alert.get("creationTime"))
        if created is None:
            self.check.log.debug(
                "[%s] Skipping alert age for %s: missing or invalid creationTime", self._pc_label, alert.get("extId")
            )
            return
        now = get_timestamp(get_current_datetime())
        # Clamp: Agent and Prism Central clocks may disagree.
        self.check.gauge("alert.age", max(0.0, now - created), tags=self._build_alert_tags(alert))

    def _reconcile_alerts(self) -> int:
        """Reconcile open alerts against the unresolved-alerts API and emit per-state metrics.

        Returns the number of alerts currently tracked as open, so the check summary reflects
        active tracking rather than just this cycle's state changes (which are 0 on quiet cycles).
        """
        try:
            alerts = self._list_alerts_unresolved()
        except Exception:
            self.check.log.warning(
                "[%s] Failed to list unresolved alerts; re-emitting cached gauges for %d tracked alerts.",
                self._pc_label,
                len(self._open_alerts),
            )
            self._reemit_cached_gauges()
            raise

        # Capture all unresolved ids before applying resource_filters so we can distinguish
        # alerts that truly left the unresolved set (deleted/resolved upstream) from alerts
        # that are still open in Prism Central but no longer match the configured filters.
        unfiltered_ids = frozenset(a.get("extId") for a in alerts if a.get("extId"))

        alerts = [a for a in alerts if self._should_collect_activity_item(a, "alert")]
        api_alerts = {a.get("extId"): a for a in alerts if a.get("extId")}

        # Pre-compute set diffs before mutating _open_alerts so loop ordering is safe.
        new_ids = api_alerts.keys() - self._open_alerts.keys()
        gone_ids = frozenset(self._open_alerts.keys() - unfiltered_ids)
        filter_excluded_ids = frozenset(self._open_alerts.keys() - api_alerts.keys() - gone_ids)
        still_tracked = api_alerts.keys() & self._open_alerts.keys()

        self._track_new_alerts(new_ids, api_alerts)
        self._emit_resolved_alerts(gone_ids)
        self._drop_filter_excluded(filter_excluded_ids)
        transitioned = self._emit_alert_transitions(still_tracked, api_alerts)
        self._emit_heartbeats_and_gauges(transitioned)
        return len(self._open_alerts)

    def _drop_filter_excluded(self, filter_excluded_ids: frozenset[str]) -> None:
        """Stop tracking alerts that are still open in Prism Central but no longer match
        the configured resource_filters. No resolution event or metric is emitted: the
        alert is not resolved, it's just no longer in scope for this integration. Per-alert
        monitors auto-recover naturally once heartbeats stop landing.
        """
        for ext_id in filter_excluded_ids:
            self._open_alerts.pop(ext_id, None)
            self.check.log.info(
                "[%s] Alert %s no longer matches resource_filters; dropping from tracking "
                "without emitting a resolution event.",
                self._pc_label,
                ext_id,
            )

    def _reemit_cached_gauges(self) -> None:
        """Keep per-alert monitors firing while the unresolved-alerts API is unavailable."""
        for alert in self._open_alerts.values():
            self._submit_state_metric(alert, self._alert_state(alert), 1)
            self._submit_alert_age(alert)

    def _track_new_alerts(self, new_ids: set[str], api_alerts: dict[str, dict]) -> int:
        for ext_id in new_ids:
            self._open_alerts[ext_id] = api_alerts[ext_id]
        return len(new_ids)

    def _emit_resolved_alerts(self, gone_ids: frozenset[str]) -> int:
        emitted = 0
        for ext_id in gone_ids:
            cached = self._open_alerts.pop(ext_id)
            # GET-by-id is required: the cached payload only has the open-state alert, but
            # the resolution event needs resolvedTime / resolvedByUsername / isAutoResolved
            # which only exist on the post-resolution payload.
            try:
                resolved = self._get_alert(ext_id)
            except HTTPClientStatusError:
                # Transient HTTP failure (already logged in _get_alert). Restore tracking
                # so we retry on the next cycle rather than misclassifying as deleted.
                self._open_alerts[ext_id] = cached
                continue
            if resolved is None:
                # The alert is gone from the unresolved list AND the GET-by-id returned 404:
                # the alert was deleted in Prism Central, not resolved. We still emit a
                # resolution event from cached metadata, but it carries no resolvedBy /
                # resolvedTime / isAutoResolved, so operators will see a bare "Resolved".
                self.check.log.info(
                    "[%s] Alert %s no longer accessible from Prism Central (deleted); "
                    "emitting resolution event from cached metadata.",
                    self._pc_label,
                    ext_id,
                )
            self._emit_resolution_event(resolved or cached, cached_tags_alert=cached)
            emitted += 1
        return emitted

    def _emit_alert_transitions(self, still_tracked: set[str], api_alerts: dict[str, dict]) -> set[str]:
        transitioned: set[str] = set()
        for ext_id in still_tracked:
            old_alert = self._open_alerts[ext_id]
            new_alert = api_alerts[ext_id]
            old_state = self._alert_state(old_alert)
            new_state = self._alert_state(new_alert)
            if old_state != new_state:
                self._submit_state_metric(old_alert, old_state, 0)
                self._emit_transition_event(new_alert, old_state, new_state)
                transitioned.add(ext_id)
            self._open_alerts[ext_id] = new_alert
        return transitioned

    def _emit_heartbeats_and_gauges(self, transitioned: set[str]) -> None:
        # Heartbeat each tracked alert every cycle so event-based monitors don't auto-resolve
        # when the rollup window lapses. Transition cycles skip the heartbeat because the
        # transition event has already landed under the same aggregation_key.
        for ext_id, alert in self._open_alerts.items():
            if ext_id not in transitioned:
                self._process_alert(alert)
            self._submit_state_metric(alert, self._alert_state(alert), 1)
            self._submit_alert_age(alert)

    def _list_activity(
        self, endpoint: str, time_field: str, start_time_str: str, extra_filter: str | None = None
    ) -> list[dict]:
        """Fetch activity items from Prism Central, optionally OR-ing an extra filter into the time filter."""
        time_filter = f"{time_field} gt {start_time_str}"
        params = {
            "$filter": f"{time_filter} or {extra_filter}" if extra_filter else time_filter,
            "$orderBy": f"{time_field} asc",
        }
        return self.check._get_paginated_request_data(endpoint, params=params)

    def _list_alerts_unresolved(self) -> list[dict]:
        """Fetch all currently-unresolved alerts (the source of truth each cycle)."""
        params = {
            "$filter": "isResolved eq false",
            "$orderBy": "lastUpdatedTime asc",
        }
        alerts = self.check._get_paginated_request_data("api/monitoring/v4.0/serviceability/alerts", params=params)
        # Safety net: warn loudly if the server returns resolved alerts despite our $filter.
        filtered = [a for a in alerts if not a.get("isResolved")]
        if len(filtered) != len(alerts):
            self.check.log.warning(
                "[%s] Server returned %d resolved alerts under $filter=isResolved eq false; verify Prism Central API.",
                self._pc_label,
                len(alerts) - len(filtered),
            )
        return filtered

    def _get_alert(self, alert_ext_id: str) -> dict | None:
        """Fetch an alert detail by ID, deduplicated within a single check run.

        Returns None only when Prism Central confirms the alert no longer exists (HTTP 404).
        Transient failures (5xx, network, JSON decode) propagate so the caller does not
        misclassify them as deletions and emit degraded resolution events.
        """
        if cached := self._alert_fetch_cache.get(alert_ext_id):
            return cached
        try:
            alert = self.check._get_request_data(f"api/monitoring/v4.0/serviceability/alerts/{alert_ext_id}")
        except HTTPClientStatusError as e:
            if e.response is not None and e.response.status_code == 404:
                self.check.log.debug("[%s] Alert %s not found (404).", self._pc_label, alert_ext_id)
                return None
            self.check.log.warning("[%s] Transient HTTP error fetching alert %s: %s", self._pc_label, alert_ext_id, e)
            raise
        if alert:
            self._alert_fetch_cache[alert_ext_id] = alert
        return alert

    def _process_event(self, event: dict) -> None:
        """Process and send a single event to Datadog."""
        event_title = event.get("eventType", "Nutanix Event")
        event_message = event.get("message", "")
        created_time = event.get("creationTime")
        classifications = event.get("classifications", [])
        alert_type = "info"

        # Render template variables in message from parameters
        if parameters := event.get("parameters"):
            event_message = self._render_message(event_message, parameters)

        # Extract entity information for tagging
        event_tags = self.check.base_tags.copy()

        self._add_cluster_name_tag(event_tags, event.get("sourceClusterUUID", event.get("clusterUUID")))

        for classification in classifications:
            event_tags.append(f"ntnx_event_classification:{classification}")

        self._add_source_entity_tags(event_tags, event)

        # Distinguish Prism Central events from tasks
        event_tags.append("ntnx_type:event")

        self.check.event(
            {
                "timestamp": self._parse_timestamp(created_time)
                if created_time
                else get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": event_title,
                "msg_text": event_message,
                "alert_type": alert_type,
                "source_type_name": self.check.__NAMESPACE__,
                "tags": event_tags,
            }
        )

    def _process_audit(self, audit: dict) -> None:
        """Process and send a single audit to Datadog."""
        audit_id = audit.get("extId", "unknown")

        # Get cluster context for logging and tagging
        cluster_ref = audit.get("clusterReference")
        cluster_label = ""
        if cluster_ref:
            cluster_id = cluster_ref.get("extId")
            if cluster_id and cluster_id in self.check.cluster_names:
                cluster_label = f"[{self.check.cluster_names[cluster_id]}]"

        # Log audit submission for duplicate debugging
        self.check.log.debug(
            "[%s]%s Submitting audit - ID: %s, CreationTime: %s",
            self._pc_label,
            cluster_label,
            audit_id,
            audit.get("creationTime", "unknown"),
        )

        audit_type = audit.get("auditType", "Nutanix Audit")
        operation_type = audit.get("operationType")
        message = audit.get("message", "")
        created_time = audit.get("creationTime")

        # Render template variables in message from parameters
        if parameters := audit.get("parameters"):
            message = self._render_message(message, parameters)

        audit_tags = self.check.base_tags.copy()
        audit_tags.append(f"ntnx_audit_type:{audit_type}")
        if operation_type:
            audit_tags.append(f"ntnx_operation_type:{operation_type}")

        if cluster_ref:
            self._add_cluster_name_tag(audit_tags, cluster_ref.get("extId"), cluster_ref.get("name"))

        self._add_source_entity_tags(audit_tags, audit)

        if user_ref := audit.get("userReference"):
            if user_name := user_ref.get("name"):
                audit_tags.append(f"ntnx_user_name:{user_name}")

        affected_entities = audit.get("affectedEntities", [])
        for entity in affected_entities:
            if entity_type := entity.get("type"):
                audit_tags.append(f"ntnx_affected_entity_type:{entity_type}")
            if entity_name := entity.get("name"):
                audit_tags.append(f"ntnx_affected_entity_name:{entity_name}")

        audit_tags.append("ntnx_type:audit")

        self.check.event(
            {
                "timestamp": self._parse_timestamp(created_time)
                if created_time
                else get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": f"Audit: {audit_type}",
                "msg_text": message,
                "alert_type": "info",
                "source_type_name": self.check.__NAMESPACE__,
                "tags": audit_tags,
            }
        )

    def _render_message(self, message: str, parameters: list[dict]) -> str:
        """Render template variables in a message using parameter values."""
        if not message or not parameters:
            return message

        # Build parameter map from parameters array
        param_map = {}
        for param in parameters:
            param_name = param.get("paramName")
            if not param_name:
                continue

            param_value = param.get("paramValue", {})
            # Extract value based on type
            if "stringValue" in param_value:
                param_map[param_name] = param_value["stringValue"]
            elif "intValue" in param_value:
                param_map[param_name] = str(param_value["intValue"])
            elif "boolValue" in param_value:
                param_map[param_name] = str(param_value["boolValue"])

        # Render template using format_map (handles {variable} syntax)
        try:
            return message.format_map(_SafeDict(**param_map))
        except Exception as e:
            self.check.log.debug("Failed to render alert message template: %s", e)
            return message

    def _build_alert_tags(self, alert: dict, status: str | None = None) -> list[str]:
        """Build the alert tag set; pass status only for events (metrics encode state in the name)."""
        tags = self.check.base_tags.copy()
        if ext_id := alert.get("extId"):
            tags.append(f"ntnx_alert_ext_id:{ext_id}")
        if alert_type := alert.get("alertType"):
            tags.append(f"ntnx_alert_type:{alert_type}")
        if severity := alert.get("severity"):
            tags.append(f"ntnx_alert_severity:{severity}")
        if (user_defined := alert.get("isUserDefined")) is not None:
            tags.append(f"ntnx_alert_user_defined:{str(user_defined).lower()}")
        if service_name := alert.get("serviceName"):
            tags.append(f"ntnx_alert_service:{service_name}")

        self._add_cluster_name_tag(tags, alert.get("clusterUUID"))
        self._add_cluster_name_tag(tags, alert.get("originatingClusterUUID"), tag_name="ntnx_originating_cluster_name")

        for classification in alert.get("classifications", []) or []:
            tags.append(f"ntnx_alert_classification:{classification}")
        for impact in alert.get("impactTypes", []) or []:
            tags.append(f"ntnx_alert_impact:{impact}")

        self._add_source_entity_tags(tags, alert)

        tags.append("ntnx_type:alert")
        if status is not None:
            tags.append(f"ntnx_alert_status:{status}")
        return tags

    def _process_alert(self, alert: dict) -> None:
        """Process and send a single alert to Datadog."""
        ext_id = alert.get("extId", "")
        title = alert.get("title", "Nutanix Alert")
        message = alert.get("message", "")
        is_acknowledged = alert.get("isAcknowledged", False)

        if parameters := alert.get("parameters"):
            title = self._render_message(title, parameters)
            message = self._render_message(message, parameters)

        # Acknowledged alerts soften to "warning" regardless of severity (operator already triaging).
        event_alert_type = "warning" if is_acknowledged else SEVERITY_TO_ALERT_TYPE.get(alert.get("severity"), "info")
        alert_tags = self._build_alert_tags(alert, "acknowledged" if is_acknowledged else "open")

        self.check.event(
            {
                # Stamp at observation time, not creationTime: this event feeds the monitor's
                # trailing rollup window, so back-dating would auto-recover it while still open.
                "timestamp": get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": f"Alert: {title}",
                "msg_text": message,
                "alert_type": event_alert_type,
                "source_type_name": self.check.__NAMESPACE__,
                "tags": alert_tags,
                "aggregation_key": f"nutanix-alert-{ext_id}",
            }
        )

    def _emit_resolution_event(self, alert: dict, cached_tags_alert: dict | None = None) -> None:
        """Emit resolution event, close prev-state gauge, and register a one-shot resolution count."""
        ext_id = alert.get("extId", "")
        title = alert.get("title", "Nutanix Alert")
        resolved_time = alert.get("resolvedTime")
        resolved_by = alert.get("resolvedByUsername")
        is_auto_resolved = alert.get("isAutoResolved", False)

        if parameters := alert.get("parameters"):
            title = self._render_message(title, parameters)

        msg_text = "Auto-resolved" if is_auto_resolved else f"Resolved by {resolved_by}" if resolved_by else "Resolved"

        prev_alert = cached_tags_alert or alert
        prev_state = self._alert_state(prev_alert)
        metric_tags = self._build_alert_tags(prev_alert)
        event_tags = [
            *metric_tags,
            "ntnx_alert_status:resolved",
            f"ntnx_alert_auto_resolved:{str(is_auto_resolved).lower()}",
        ]

        self.check.event(
            {
                "timestamp": self._parse_timestamp(resolved_time)
                if resolved_time
                else get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": f"Alert Resolved: {title}",
                "msg_text": msg_text,
                "alert_type": "success",
                "source_type_name": self.check.__NAMESPACE__,
                "aggregation_key": f"nutanix-alert-{ext_id}",
                "tags": event_tags,
            }
        )

        self.check.gauge(f"alert.{prev_state}", 0, tags=metric_tags)
        self.check.gauge("alert.age", 0, tags=metric_tags)
        # count, not gauge: alerts can transition resolved -> open with the same extId,
        # and a gauge would stay at 1 indefinitely, falsely indicating "resolved" after reopen.
        self.check.count("alert.resolved", 1, tags=metric_tags)

    def _emit_transition_event(self, alert: dict, old_state: str, new_state: str) -> None:
        """Emit an event when a tracked alert's state changes (open <-> acknowledged)."""
        ext_id = alert.get("extId", "")
        title = alert.get("title", "Nutanix Alert")
        if parameters := alert.get("parameters"):
            title = self._render_message(title, parameters)

        if new_state == "acknowledged":
            prefix = "Alert acknowledged"
            who = alert.get("acknowledgedByUsername")
            msg_text = f"Acknowledged by {who}" if who else "Acknowledged"
            event_alert_type = "warning"
            timestamp_field = alert.get("acknowledgedTime")
        else:  # acknowledged -> open
            prefix = "Alert reopened"
            msg_text = "Alert is no longer acknowledged"
            event_alert_type = SEVERITY_TO_ALERT_TYPE.get(alert.get("severity"), "info")
            # Nutanix has no dedicated "reopenedTime" field; lastUpdatedTime is the closest signal.
            timestamp_field = alert.get("lastUpdatedTime")

        self.check.event(
            {
                "timestamp": self._parse_timestamp(timestamp_field)
                if timestamp_field
                else get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": f"{prefix}: {title}",
                "msg_text": msg_text,
                "alert_type": event_alert_type,
                "source_type_name": self.check.__NAMESPACE__,
                "tags": self._build_alert_tags(alert, new_state),
                "aggregation_key": f"nutanix-alert-{ext_id}",
            }
        )

    def _process_task(self, task: dict) -> None:
        """Process and send a single task to Datadog as an event."""
        task_operation = task.get("operation", "Nutanix Task")
        task_description = task.get("operationDescription", "")
        created_time = task.get("createdTime")
        status = task.get("status", "UNKNOWN")
        is_subtask = task.get("parentTask") is not None

        alert_type = {
            "SUCCEEDED": "success",
            "FAILED": "error",
            "RUNNING": "info",
            "QUEUED": "info",
            "CANCELED": "warning",
        }.get(status, "info")

        task_tags = self.check.base_tags.copy()
        task_tags.append(f"ntnx_task_status:{status}")

        for cluster_id in task.get("clusterExtIds", []):
            self._add_cluster_name_tag(task_tags, cluster_id)

        if owner := task.get("ownedBy"):
            if owner_name := owner.get("name"):
                task_tags.append(f"ntnx_owner_name:{owner_name}")

        # Extract tags and resolve alert references from affected entities
        entities_affected = task.get("entitiesAffected", [])
        alert_titles = []
        for entity in entities_affected:
            if entity_type := entity.get("rel"):
                task_tags.append(f"ntnx_entity_type:{entity_type}")
            if entity_name := entity.get("name"):
                task_tags.append(f"ntnx_entity_name:{entity_name}")

            # Enrich with rendered alert title when the entity is an alert. Best-effort:
            # a transient failure here must not abort the whole task collection cycle.
            if entity_type == "monitoring:serviceability:alert":
                try:
                    alert = self._get_alert(entity.get("extId", ""))
                except HTTPClientStatusError:
                    alert = None
                if alert:
                    title = alert.get("title", "")
                    if parameters := alert.get("parameters"):
                        title = self._render_message(title, parameters)
                    if title:
                        alert_titles.append(title)

        task_tags.append("ntnx_type:task")

        summary = task_description
        if (progress := task.get("progressPercentage")) is not None:
            summary = f"{summary} (Progress: {progress}%)".strip()
        details = [f"{label}: {value}" for field, label in TASK_DETAIL_FIELDS if (value := task.get(field))]
        sections = [summary, "\n".join(details)]
        if alert_titles:
            sections.append("Affected alerts:\n" + "\n".join(f"- {t}" for t in alert_titles))
        msg_text = "\n\n".join(section for section in sections if section)

        self.check.event(
            {
                "timestamp": self._parse_timestamp(created_time)
                if created_time
                else get_timestamp(get_current_datetime()),
                "event_type": self.check.__NAMESPACE__,
                "msg_title": f"Subtask: {task_operation}" if is_subtask else f"Task: {task_operation}",
                "msg_text": msg_text,
                "alert_type": alert_type,
                "source_type_name": self.check.__NAMESPACE__,
                "tags": task_tags,
            }
        )

    def _parse_iso(self, timestamp_str: str) -> datetime | None:
        """Parse an ISO 8601 timestamp string to a datetime object."""
        try:
            return datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            self.check.log.warning("[%s] Failed to parse timestamp: %s", self._pc_label, timestamp_str)
            return None

    def _parse_timestamp(self, timestamp_str: str) -> int | None:
        """Parse ISO 8601 timestamp string to Unix timestamp."""
        dt = self._parse_iso(timestamp_str)
        return int(dt.timestamp()) if dt else None

    def _add_source_entity_tags(self, tags: list[str], item: dict) -> None:
        """Add source entity type/name and category tags."""
        if source_entity := item.get("sourceEntity"):
            if entity_type := source_entity.get("type"):
                if entity_name := source_entity.get("name"):
                    tags.append(f"ntnx_{entity_type}_name:{entity_name}")

    def _add_cluster_name_tag(
        self,
        tags: list[str],
        cluster_id: str | None,
        fallback_name: str | None = None,
        tag_name: str = "ntnx_cluster_name",
    ) -> None:
        """Add a cluster name tag from ID lookup, with optional fallback."""
        if not cluster_id:
            return
        if cluster_id in self.check.cluster_names:
            tags.append(f"{tag_name}:{self.check.cluster_names[cluster_id]}")
        elif fallback_name:
            tags.append(f"{tag_name}:{fallback_name}")

    def _cluster_resource(self, cluster_id: str) -> tuple[str, dict]:
        """Build a cluster resource tuple from a cluster ID."""
        cluster_name = self.check.cluster_names.get(cluster_id, "")
        return ("cluster", {"extId": cluster_id, "name": cluster_name})

    def _source_entity_resource(self, item: dict) -> tuple[str, dict] | None:
        """Extract a resource tuple from the sourceEntity field if valid."""
        source_entity = item.get("sourceEntity")
        if not source_entity:
            return None
        resource_type = source_entity.get("type")
        if resource_type not in ("cluster", "host", "vm"):
            return None
        entity = {"extId": source_entity.get("extId"), "name": source_entity.get("name") or ""}
        return (resource_type, entity)

    def _extract_item_resources(self, item: dict, item_kind: str) -> list[tuple[str, dict]]:
        """Extract filterable resources from an activity item."""
        resources: list[tuple[str, dict]] = []
        if item_kind == "event":
            cluster_id = item.get("sourceClusterUUID") or item.get("clusterUUID")
            if cluster_id:
                resources.append(self._cluster_resource(cluster_id))
            if source_resource := self._source_entity_resource(item):
                resources.append(source_resource)
        elif item_kind == "task":
            for cluster_id in self._task_cluster_ids(item):
                resources.append(self._cluster_resource(cluster_id))
            for affected_entity in item.get("entitiesAffected") or []:
                relation = affected_entity.get("rel", "")
                resource_type = (
                    "cluster"
                    if "cluster" in relation
                    else "host"
                    if "host" in relation
                    else "vm"
                    if "vm" in relation
                    else None
                )
                if resource_type:
                    entity = {"extId": affected_entity.get("extId"), "name": affected_entity.get("name") or ""}
                    resources.append((resource_type, entity))
        elif item_kind == "alert":
            if cluster_id := item.get("clusterUUID"):
                resources.append(self._cluster_resource(cluster_id))
            if source_resource := self._source_entity_resource(item):
                resources.append(source_resource)
        elif item_kind == "audit":
            cluster_ref = item.get("clusterReference")
            if cluster_ref:
                cluster_id = cluster_ref.get("extId")
                if cluster_id:
                    cluster_name = cluster_ref.get("name") or self.check.cluster_names.get(cluster_id, "")
                    resources.append(("cluster", {"extId": cluster_id, "name": cluster_name}))
            if source_resource := self._source_entity_resource(item):
                resources.append(source_resource)
        return resources

    def _should_collect_activity_item(self, item: dict, item_kind: str) -> bool:
        """Return True if the activity item should be collected per resource_filters."""
        resource_filters = self.check.resource_filters
        if not resource_filters:
            return True
        return self._item_resources_in_scope(item, item_kind) and should_collect_activity(
            item_kind, item, resource_filters, self.check.log
        )

    def _item_resources_in_scope(self, item: dict, item_kind: str) -> bool:
        """Return True if every cluster, host and VM the item references passes resource_filters."""
        resource_filters = self.check.resource_filters
        if not resource_filters:
            return True
        return all(
            should_collect_resource(resource_type, entity, resource_filters, self.check.log)
            for resource_type, entity in self._extract_item_resources(item, item_kind)
        )

    def _filter_after_time(self, items: list[dict], last_time_str: str | None, field_name: str) -> list[dict]:
        """Filter items to those strictly after the last submitted time."""
        if not last_time_str:
            return items

        last_time = self._parse_iso(last_time_str)
        if not last_time:
            return items

        filtered = []
        for item in items:
            item_time_str = item.get(field_name)
            if not item_time_str:
                continue
            item_time = self._parse_iso(item_time_str)
            if item_time and item_time > last_time:
                filtered.append(item)

        return filtered

    def _find_max_timestamp(self, items: list[dict], field_name: str) -> str | None:
        """Find the maximum timestamp among all items."""
        max_time = None
        max_time_str = None

        for item in items:
            item_time_str = item.get(field_name)
            if not item_time_str:
                continue
            item_time = self._parse_iso(item_time_str)
            if item_time and (max_time is None or item_time > max_time):
                max_time = item_time
                max_time_str = item_time_str

        return max_time_str
