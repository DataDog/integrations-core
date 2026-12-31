# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import pytest

from ddev.cli.validate.all.github import (
    format_pr_comment,
    format_step_summary,
    get_pr_number,
    parse_pr_number_from_event,
    parse_pr_number_from_ref,
)
from ddev.cli.validate.all.orchestrator import VALIDATIONS, ValidationConfig, ValidationResult

CONFIGS = {
    "ci": ValidationConfig(description="Validate CI configuration and code coverage settings", repo_wide=True),
    "config": ValidationConfig(description="Validate default configuration files against spec.yaml"),
    "metadata": ValidationConfig(description="Validate metadata.csv metric definitions"),
}

# --- parse_pr_number_from_event ---


@pytest.mark.parametrize(
    "content, expected",
    [
        pytest.param('{"pull_request": {"number": 42}}', 42, id="happy-path"),
        pytest.param("{bad json}", None, id="malformed-json"),
        pytest.param("[]", None, id="not-an-object"),
        pytest.param("{}", None, id="missing-pr-key"),
        pytest.param('{"pull_request": "bad"}', None, id="pr-not-dict"),
        pytest.param('{"pull_request": {}}', None, id="missing-number"),
        pytest.param('{"pull_request": {"number": "x"}}', None, id="number-not-int"),
    ],
)
def test_parse_pr_number_from_event(tmp_path, content, expected):
    event_file = tmp_path / "event.json"
    event_file.write_text(content)
    assert parse_pr_number_from_event(str(event_file)) == expected


def test_parse_pr_number_from_event_file_not_found():
    assert parse_pr_number_from_event("/nonexistent/event.json") is None


# --- parse_pr_number_from_ref ---


@pytest.mark.parametrize(
    "ref, expected",
    [
        pytest.param("refs/pull/99/merge", 99, id="valid-ref"),
        pytest.param("refs/heads/main", None, id="branch-ref"),
        pytest.param("refs/pull/notanumber/merge", None, id="non-numeric-ref"),
        pytest.param("refs/pull//merge", None, id="empty-number"),
        pytest.param("", None, id="empty-string"),
    ],
)
def test_parse_pr_number_from_ref(ref, expected):
    assert parse_pr_number_from_ref(ref) == expected


# --- get_pr_number ---


@pytest.mark.parametrize(
    "event_name",
    [
        pytest.param("push", id="push-event"),
        pytest.param("merge_group", id="merge-group-event"),
    ],
)
def test_get_pr_number_non_pr_events(mock_app, monkeypatch, event_name):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)

    assert get_pr_number(mock_app) is None
    mock_app.display_warning.assert_not_called()


def test_get_pr_number_no_event_name(mock_app):
    assert get_pr_number(mock_app) is None
    mock_app.display_warning.assert_not_called()


def test_get_pr_number_from_event_file(mock_app, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    event_file = tmp_path / "event.json"
    event_file.write_text('{"pull_request": {"number": 42}}')
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))

    assert get_pr_number(mock_app) == 42


def test_get_pr_number_from_ref_fallback(mock_app, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_REF", "refs/pull/99/merge")

    assert get_pr_number(mock_app) == 99


def test_get_pr_number_warns_on_event_file_failure(mock_app, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "missing.json"))

    assert get_pr_number(mock_app) is None
    mock_app.display_warning.assert_called()


def test_get_pr_number_warns_when_no_source_available(mock_app, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")

    assert get_pr_number(mock_app) is None
    mock_app.display_warning.assert_called()


# --- format_pr_comment ---


def test_format_pr_comment_all_passed(helpers):
    results = {
        "config": ValidationResult(name="config", success=True, stdout="ok", stderr="", duration=1.0),
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        All 2 validations passed.

        <details>
        <summary>Show details</summary>

        | Validation | Description | Status |
        |---|---|---|
        | `ci` | Validate CI configuration and code coverage settings | ✅ |
        | `config` | Validate default configuration files against spec.yaml | ✅ |

        </details>""")
    assert format_pr_comment(results, CONFIGS, "changed", list(results)) == expected


def test_format_pr_comment_one_failure_with_target(helpers):
    results = {
        "config": ValidationResult(name="config", success=False, stdout="error output", stderr="", duration=1.0),
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        | Validation | Description | Status |
        |---|---|---|
        | `config` | Validate default configuration files against spec.yaml | ❌ |

        Run `ddev validate all changed --fix` to attempt to auto-fix supported validations.

        <details>
        <summary>Passed validations (1)</summary>

        | Validation | Description | Status |
        |---|---|---|
        | `ci` | Validate CI configuration and code coverage settings | ✅ |

        </details>""")
    assert format_pr_comment(results, CONFIGS, "changed", list(results)) == expected


def test_format_pr_comment_all_failures_no_details_section(helpers):
    results = {
        "config": ValidationResult(name="config", success=False, stdout="fail", stderr="", duration=1.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        | Validation | Description | Status |
        |---|---|---|
        | `config` | Validate default configuration files against spec.yaml | ❌ |

        Run `ddev validate all --fix` to attempt to auto-fix supported validations.""")
    assert format_pr_comment(results, CONFIGS, None, list(results)) == expected


def test_format_pr_comment_no_fix_command_when_all_pass():
    results = {
        "config": ValidationResult(name="config", success=True, stdout="ok", stderr="", duration=1.0),
    }
    comment = format_pr_comment(results, CONFIGS, None, list(results))
    assert "All 1 validations passed." in comment
    assert "ddev validate all" not in comment


def test_format_pr_comment_with_error_and_warning(helpers):
    results = {
        "config": ValidationResult(name="config", success=False, stdout="bad", stderr="", duration=1.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        > **Error:** Error running validations: boom

        > **Warning:** Could not determine PR number

        | Validation | Description | Status |
        |---|---|---|
        | `config` | Validate default configuration files against spec.yaml | ❌ |

        Run `ddev validate all --fix` to attempt to auto-fix supported validations.""")
    assert (
        format_pr_comment(
            results,
            CONFIGS,
            None,
            list(results),
            error="Error running validations: boom",
            warning="Could not determine PR number",
        )
        == expected
    )


def test_format_pr_comment_does_not_include_output():
    results = {
        "config": ValidationResult(name="config", success=False, stdout="secret error output", stderr="", duration=1.0),
    }
    comment = format_pr_comment(results, CONFIGS, None, list(results))
    assert "secret error output" not in comment


def test_failure_guidance_rendered_in_failed_description_cell():
    configs = {"config": ValidationConfig(description="d", failure_guidance="Guidance for fixing config.")}
    failed = {"config": ValidationResult(name="config", success=False, stdout="", stderr="", duration=1.0)}
    row = "| `config` | d<br><br>Guidance for fixing config. | ❌ |"
    assert row in format_pr_comment(failed, configs, None, list(failed))
    assert row in format_step_summary(failed, configs, None, list(failed))

    passed = {"config": ValidationResult(name="config", success=True, stdout="", stderr="", duration=1.0)}
    assert "Guidance for fixing config." not in format_pr_comment(passed, configs, None, list(passed))
    assert "Guidance for fixing config." not in format_step_summary(passed, configs, None, list(passed))


@pytest.mark.parametrize('format_report', [format_pr_comment, format_step_summary])
def test_pr_description_draft_notice_appears_in_report(format_report):
    notice = "Draft PR: the checklist and length limit are enforced when marked ready for review."
    name = "pr-description"
    results = {name: ValidationResult(name=name, success=True, stdout=f"{notice}\n", stderr="", duration=1.0)}

    report = format_report(results, VALIDATIONS, None, [name])

    assert f"{notice} | ✅ |" in report


def test_qa_label_manifest_guidance_includes_both_choices():
    configs = {"qa-label": VALIDATIONS["qa-label"]}
    results = {
        "qa-label": ValidationResult(name="qa-label", success=False, stdout="", stderr="", duration=1.0),
    }
    comment = format_pr_comment(results, configs, None, list(results))
    assert "**To fix:** Choose exactly one QA label:" in comment
    assert "`qa/required` if the PR needs QA validation." in comment
    assert "`qa/skip-qa` if the PR does not need QA validation." in comment
    assert "<br><br>" in comment


def test_format_pr_comment_missing_config_uses_empty_description():
    results = {
        "unknown": ValidationResult(name="unknown", success=True, stdout="ok", stderr="", duration=1.0),
    }
    comment = format_pr_comment(results, CONFIGS, None, list(results))
    assert "| `unknown` |  | ✅ |" in comment


def test_format_pr_comment_incomplete_validations_warns():
    results = {
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    comment = format_pr_comment(results, CONFIGS, None, ["ci", "config", "metadata"])
    assert "2 validation(s) did not complete: `config`, `metadata`" in comment
    assert "All " not in comment
    assert "Passed validations (1)" in comment


def test_format_step_summary_incomplete_validations_warns():
    results = {
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    summary = format_step_summary(results, CONFIGS, None, ["ci", "config", "metadata"])
    assert "2 validation(s) did not complete: `config`, `metadata`" in summary


# --- format_step_summary ---


def test_format_step_summary_all_passed(helpers):
    results = {
        "config": ValidationResult(name="config", success=True, stdout="ok", stderr="", duration=1.0),
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        | Validation | Description | Status |
        |---|---|---|
        | `ci` | Validate CI configuration and code coverage settings | ✅ |
        | `config` | Validate default configuration files against spec.yaml | ✅ |""")
    assert format_step_summary(results, CONFIGS, "changed", list(results)) == expected


def test_format_step_summary_with_failures(helpers):
    results = {
        "config": ValidationResult(name="config", success=False, stdout="error", stderr="", duration=1.0),
        "ci": ValidationResult(name="ci", success=True, stdout="ok", stderr="", duration=2.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        | Validation | Description | Status |
        |---|---|---|
        | `ci` | Validate CI configuration and code coverage settings | ✅ |
        | `config` | Validate default configuration files against spec.yaml | ❌ |

        Run `ddev validate all changed --fix` to attempt to auto-fix supported validations.""")
    assert format_step_summary(results, CONFIGS, "changed", list(results)) == expected


def test_format_step_summary_no_fix_when_all_pass():
    results = {
        "config": ValidationResult(name="config", success=True, stdout="ok", stderr="", duration=1.0),
    }
    summary = format_step_summary(results, CONFIGS, None, list(results))
    assert "ddev validate all" not in summary


def test_format_step_summary_with_error_and_warning(helpers):
    results = {
        "config": ValidationResult(name="config", success=False, stdout="bad", stderr="", duration=1.0),
    }
    expected = helpers.dedent("""
        ## Validation Report

        > **Error:** boom

        > **Warning:** no PR

        | Validation | Description | Status |
        |---|---|---|
        | `config` | Validate default configuration files against spec.yaml | ❌ |

        Run `ddev validate all --fix` to attempt to auto-fix supported validations.""")
    assert format_step_summary(results, CONFIGS, None, list(results), error="boom", warning="no PR") == expected
