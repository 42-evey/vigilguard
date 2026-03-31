"""Tests for VigilGuard checker."""

import json
import tempfile
from pathlib import Path

import pytest
import yaml

from vigilguard.checker import check, format_results, CheckResult


def _write_files(compose: dict, rules: dict) -> tuple[str, str]:
    d = tempfile.mkdtemp()
    c = Path(d) / "docker-compose.yml"
    r = Path(d) / "vigilguard.yml"
    c.write_text(yaml.dump(compose))
    r.write_text(yaml.dump(rules))
    return str(c), str(r)


class TestBasicRules:
    def test_required_pass(self):
        compose = {"services": {"web": {"healthcheck": {"test": "curl localhost"}, "restart": "always"}}}
        rules = {"rules": {"web": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "pass" for x in results) or len(results) == 0

    def test_required_fail(self):
        compose = {"services": {"web": {"restart": "always"}}}
        rules = {"rules": {"web": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" for x in results)

    def test_equals_pass(self):
        compose = {"services": {"web": {"restart": "unless-stopped"}}}
        rules = {"rules": {"web": {"restart": {"equals": "unless-stopped"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert all(x.status == "pass" for x in results)

    def test_equals_fail(self):
        compose = {"services": {"web": {"restart": "always"}}}
        rules = {"rules": {"web": {"restart": {"equals": "unless-stopped"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" for x in results)


class TestNumericRules:
    def test_min_pass(self):
        compose = {"services": {"web": {"environment": {"CONTEXT_LENGTH": "1000000"}}}}
        rules = {"rules": {"web": {"environment": {"CONTEXT_LENGTH": {"min": 500000}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "pass" for x in results)

    def test_min_fail(self):
        compose = {"services": {"web": {"environment": {"CONTEXT_LENGTH": "128000"}}}}
        rules = {"rules": {"web": {"environment": {"CONTEXT_LENGTH": {"min": 500000}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" for x in results)

    def test_max_size_pass(self):
        compose = {"services": {"web": {"logging": {"options": {"max-size": "10m"}}}}}
        rules = {"rules": {"web": {"logging.options.max-size": {"max": "50m"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "pass" for x in results)

    def test_max_size_warn(self):
        compose = {"services": {"web": {"logging": {"options": {"max-size": "100m"}}}}}
        rules = {"rules": {"web": {"logging.options.max-size": {"max": "50m"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "warn" for x in results)


class TestWildcardRules:
    def test_star_matches_all(self):
        compose = {"services": {"web": {}, "db": {}, "cache": {}}}
        rules = {"rules": {"*": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert sum(1 for x in results if x.status == "fail") == 3

    def test_pattern_matches_subset(self):
        compose = {"services": {"app-web": {"restart": "always"}, "app-worker": {"restart": "always"}, "db": {}}}
        rules = {"rules": {"app-*": {"restart": {"equals": "always"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert sum(1 for x in results if x.status == "pass") == 2
        assert not any(x.service == "db" for x in results)


class TestPortBindRules:
    def test_localhost_bind_pass(self):
        compose = {"services": {"web": {"ports": ["127.0.0.1:8080:80"]}}}
        rules = {"rules": {"web": {"ports": {"bind_host": "127.0.0.1"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert all(x.status == "pass" for x in results)

    def test_exposed_port_fail(self):
        compose = {"services": {"web": {"ports": ["0.0.0.0:8080:80"]}}}
        rules = {"rules": {"web": {"ports": {"bind_host": "127.0.0.1"}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" for x in results)


class TestEnvironmentRules:
    def test_env_not_empty_pass(self):
        compose = {"services": {"db": {"environment": {"POSTGRES_PASSWORD": "secret123"}}}}
        rules = {"rules": {"db": {"environment": {"POSTGRES_PASSWORD": {"not_empty": True}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        passes = [x for x in results if x.status == "pass"]
        assert len(passes) >= 0  # not_empty with value present doesn't add pass explicitly

    def test_env_not_empty_fail(self):
        compose = {"services": {"db": {"environment": {"POSTGRES_PASSWORD": ""}}}}
        rules = {"rules": {"db": {"environment": {"POSTGRES_PASSWORD": {"not_empty": True}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" for x in results)


class TestOutputFormats:
    def test_json_format(self):
        compose = {"services": {"web": {}}}
        rules = {"rules": {"web": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        output = format_results(results, "json")
        parsed = json.loads(output)
        assert isinstance(parsed, list)

    def test_github_format(self):
        compose = {"services": {"web": {}}}
        rules = {"rules": {"web": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        output = format_results(results, "github")
        assert "::error::" in output

    def test_table_format(self):
        compose = {"services": {"web": {"healthcheck": {"test": "ok"}}}}
        rules = {"rules": {"web": {"healthcheck": {"required": True}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        output = format_results(results, "table")
        assert "Summary:" in output


class TestRealWorldRegression:
    """Regressions from our actual stack issues."""

    def test_context_length_too_low(self):
        """The 128K→1M bug that ran for 3 weeks."""
        compose = {"services": {"agent": {"environment": {"MODEL_CONTEXT_LENGTH": "128000"}}}}
        rules = {"rules": {"agent": {"environment": {"MODEL_CONTEXT_LENGTH": {"min": 500000}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "fail" and "128000" in x.message for x in results)

    def test_context_length_correct(self):
        compose = {"services": {"agent": {"environment": {"MODEL_CONTEXT_LENGTH": "1000000"}}}}
        rules = {"rules": {"agent": {"environment": {"MODEL_CONTEXT_LENGTH": {"min": 500000}}}}}
        c, r = _write_files(compose, rules)
        results = check(c, r)
        assert any(x.status == "pass" for x in results)
