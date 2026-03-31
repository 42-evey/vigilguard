"""Core rule engine — parse rules, check compose against them."""

import re
from pathlib import Path
from typing import Any

import yaml


class CheckResult:
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"

    def __init__(self, status: str, service: str, rule: str, message: str, actual: Any = None, expected: Any = None):
        self.status = status
        self.service = service
        self.rule = rule
        self.message = message
        self.actual = actual
        self.expected = expected

    def __repr__(self):
        icon = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[self.status]
        return f" {icon}  {self.service}: {self.message}"


def _get_nested(d: dict, path: str, default=None):
    """Get a nested value from a dict using dot notation: 'deploy.resources.limits.memory'."""
    keys = path.split(".")
    for key in keys:
        if isinstance(d, dict):
            d = d.get(key, default)
        else:
            return default
    return d


def _parse_size(s: str) -> int:
    """Parse Docker size strings like '10m', '2g' to bytes."""
    if not isinstance(s, str):
        return int(s) if s else 0
    s = s.strip().lower()
    multipliers = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
    for suffix, mult in multipliers.items():
        if s.endswith(suffix):
            return int(float(s[:-1]) * mult)
    return int(s)


def _matches_pattern(pattern: str, name: str) -> bool:
    """Match service name against wildcard pattern."""
    if pattern == "*":
        return True
    regex = pattern.replace("*", ".*")
    return bool(re.fullmatch(regex, name))


def _check_rule(value: Any, constraint: dict, path: str, service: str) -> list[CheckResult]:
    """Apply a single constraint to a value."""
    results = []

    if "required" in constraint:
        if constraint["required"] and value is None:
            results.append(CheckResult(
                CheckResult.FAIL, service, path,
                f"{path} not defined (rule: required)",
            ))
        return results

    if "present" in constraint:
        if constraint["present"] and (value is None or value == ""):
            results.append(CheckResult(
                CheckResult.FAIL, service, path,
                f"{path} is empty (rule: present)",
            ))
        return results

    if "not_empty" in constraint:
        if constraint["not_empty"] and (not value or str(value).strip() == ""):
            results.append(CheckResult(
                CheckResult.FAIL, service, path,
                f"{path} is empty (rule: not_empty)",
            ))
        return results

    if "equals" in constraint:
        expected = constraint["equals"]
        if str(value) != str(expected):
            results.append(CheckResult(
                CheckResult.FAIL, service, path,
                f"{path} = {value!r} (rule: equals {expected!r})",
                actual=value, expected=expected,
            ))
        else:
            results.append(CheckResult(
                CheckResult.PASS, service, path,
                f"{path} = {value!r}",
            ))
        return results

    if "min" in constraint:
        try:
            actual_num = _parse_size(str(value)) if value else 0
            min_num = _parse_size(str(constraint["min"])) if isinstance(constraint["min"], str) else int(constraint["min"])
            if actual_num < min_num:
                results.append(CheckResult(
                    CheckResult.FAIL, service, path,
                    f"{path} = {value} (rule: min {constraint['min']})",
                    actual=value, expected=f">= {constraint['min']}",
                ))
            else:
                results.append(CheckResult(
                    CheckResult.PASS, service, path,
                    f"{path} = {value} (>= {constraint['min']})",
                ))
        except (ValueError, TypeError):
            results.append(CheckResult(
                CheckResult.WARN, service, path,
                f"{path} = {value!r} (cannot compare with min {constraint['min']})",
            ))
        return results

    if "max" in constraint:
        try:
            actual_num = _parse_size(str(value)) if value else 0
            max_num = _parse_size(str(constraint["max"])) if isinstance(constraint["max"], str) else int(constraint["max"])
            if actual_num > max_num:
                results.append(CheckResult(
                    CheckResult.WARN, service, path,
                    f"{path} = {value} (rule: max {constraint['max']})",
                    actual=value, expected=f"<= {constraint['max']}",
                ))
            else:
                results.append(CheckResult(
                    CheckResult.PASS, service, path,
                    f"{path} = {value} (<= {constraint['max']})",
                ))
        except (ValueError, TypeError):
            results.append(CheckResult(
                CheckResult.WARN, service, path,
                f"{path} = {value!r} (cannot compare with max {constraint['max']})",
            ))
        return results

    if "bind_host" in constraint:
        expected_host = constraint["bind_host"]
        if isinstance(value, list):
            for port in value:
                port_str = str(port)
                if not port_str.startswith(expected_host):
                    results.append(CheckResult(
                        CheckResult.FAIL, service, f"{path}",
                        f"port {port_str} not bound to {expected_host}",
                        actual=port_str, expected=f"starts with {expected_host}",
                    ))
                else:
                    results.append(CheckResult(
                        CheckResult.PASS, service, f"{path}",
                        f"port {port_str} bound to {expected_host}",
                    ))
        return results

    if "min_count" in constraint:
        count = len(value) if isinstance(value, (list, dict)) else 0
        if count < constraint["min_count"]:
            results.append(CheckResult(
                CheckResult.FAIL, service, path,
                f"{path} has {count} items (rule: min_count {constraint['min_count']})",
            ))
        else:
            results.append(CheckResult(
                CheckResult.PASS, service, path,
                f"{path} has {count} items",
            ))
        return results

    return results


def check(compose_path: str, rules_path: str) -> list[CheckResult]:
    """Check a docker-compose file against a vigilguard rules file."""
    compose = yaml.safe_load(Path(compose_path).read_text())
    rules = yaml.safe_load(Path(rules_path).read_text())

    services = compose.get("services", {})
    rule_defs = rules.get("rules", {})
    results = []

    for service_name, service_config in services.items():
        # Find matching rules (exact name + wildcard patterns)
        applicable_rules = {}
        for pattern, pattern_rules in rule_defs.items():
            if _matches_pattern(pattern, service_name):
                applicable_rules.update(pattern_rules or {})

        # Check each rule
        for rule_path, constraint in applicable_rules.items():
            if not isinstance(constraint, dict):
                continue

            # Handle nested paths in rule keys
            if "." in rule_path:
                value = _get_nested(service_config, rule_path)
            elif rule_path == "environment":
                # Environment rules check individual env vars
                env = service_config.get("environment", {})
                if isinstance(env, list):
                    env = {e.split("=", 1)[0]: e.split("=", 1)[1] if "=" in e else "" for e in env}
                for env_var, env_constraint in constraint.items():
                    if isinstance(env_constraint, dict):
                        value = env.get(env_var)
                        results.extend(_check_rule(value, env_constraint, f"environment.{env_var}", service_name))
                continue
            else:
                value = service_config.get(rule_path)

            results.extend(_check_rule(value, constraint, rule_path, service_name))

    return results


def format_results(results: list[CheckResult], fmt: str = "table") -> str:
    """Format check results as table, json, or github annotations."""
    if fmt == "json":
        import json
        return json.dumps([{
            "status": r.status, "service": r.service,
            "rule": r.rule, "message": r.message,
        } for r in results], indent=2)

    if fmt == "github":
        lines = []
        for r in results:
            if r.status == "fail":
                lines.append(f"::error::{r.service}: {r.message}")
            elif r.status == "warn":
                lines.append(f"::warning::{r.service}: {r.message}")
        return "\n".join(lines)

    # Default: table
    lines = []
    for r in results:
        icon = {"pass": " PASS", "warn": " WARN", "fail": " FAIL"}[r.status]
        lines.append(f"{icon}  {r.service}: {r.message}")

    passed = sum(1 for r in results if r.status == "pass")
    warned = sum(1 for r in results if r.status == "warn")
    failed = sum(1 for r in results if r.status == "fail")
    lines.append(f"\nSummary: {passed} pass, {warned} warn, {failed} fail")
    return "\n".join(lines)
