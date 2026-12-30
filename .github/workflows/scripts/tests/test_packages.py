"""Tests for _release.packages."""
import pytest
from _release.packages import (detect_from_tags, get_all_packages,
                               resolve_packages)


class TestGetAllPackages:
    def test_finds_packages(self, tmp_path):
        for name in ("postgres", "mysql", "redis"):
            about = tmp_path / name / "datadog_checks" / name / "__about__.py"
            about.parent.mkdir(parents=True)
            about.write_text('__version__ = "1.0.0"\n')

        result = get_all_packages(tmp_path)
        assert result == ["mysql", "postgres", "redis"]

    def test_empty_repo(self, tmp_path):
        assert get_all_packages(tmp_path) == []


class TestDetectFromTags:
    def test_strips_version_suffix(self):
        tags = ["postgres-1.2.3", "mysql-0.1.0", "redis-10.0.0"]
        assert detect_from_tags(tags) == ["mysql", "postgres", "redis"]

    def test_deduplicates(self):
        tags = ["postgres-1.2.3", "postgres-1.2.4"]
        assert detect_from_tags(tags) == ["postgres"]

    def test_ignores_blank_lines(self):
        tags = ["postgres-1.2.3", "", "  ", "mysql-2.0.0"]
        assert detect_from_tags(tags) == ["mysql", "postgres"]

    def test_empty_list(self):
        assert detect_from_tags([]) == []

    def test_pre_release_version_stripped(self):
        tags = ["datadog_checks_base-7.0.0rc1"]
        assert detect_from_tags(tags) == ["datadog_checks_base"]

    def test_strips_only_version_suffix(self):
        tags = ["amazon-msk-1.2.3"]
        assert detect_from_tags(tags) == ["amazon-msk"]


class TestResolvePackages:
    all_packages = ["mysql", "postgres", "redis"]

    def test_json_array(self):
        packages, mode = resolve_packages('["postgres","mysql","postgres"]', all_packages=self.all_packages)
        assert packages == ["mysql", "postgres"]
        assert mode == 'manual (["mysql","postgres"])'

    def test_auto_detect(self):
        tags = ["postgres-1.0.0", "redis-2.0.0"]
        packages, mode = resolve_packages(selected="", all_packages=self.all_packages, head_tags=tags)
        assert packages == ["postgres", "redis"]
        assert mode == "auto-detect from tags at HEAD"

    def test_unknown_package_raises(self):
        with pytest.raises(ValueError, match="Unknown packages"):
            resolve_packages('["unknown_pkg"]', all_packages=self.all_packages)

    def test_invalid_json_raises(self):
        with pytest.raises(ValueError, match="SELECTED_PACKAGES is not valid JSON"):
            resolve_packages(selected="not-json", all_packages=self.all_packages)

    def test_auto_detect_ignores_unknown_tags(self):
        # Sentinel/bootstrap tags at HEAD (e.g. dk-bootstrap-7.78.0) do not map to
        # real packages and must be ignored rather than aborting the release.
        tags = ["rabbitmq-8.5.1", "dk-bootstrap-7.78.0"]
        packages, mode = resolve_packages(
            selected="", all_packages=self.all_packages + ["rabbitmq"], head_tags=tags
        )
        assert packages == ["rabbitmq"]
        assert mode == "auto-detect from tags at HEAD"

    def test_auto_detect_all_unknown_returns_empty(self):
        tags = ["not-a-package-1.0.0"]
        packages, mode = resolve_packages(
            selected="", all_packages=self.all_packages, head_tags=tags
        )
        assert packages == []
        assert mode == "auto-detect from tags at HEAD"
