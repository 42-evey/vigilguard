#!/usr/bin/env python3
"""VigilGuard CLI — config drift detection for Docker Compose stacks.

Usage:
  vigilguard check [--compose FILE] [--rules FILE] [--format FORMAT]
  vigilguard init [--compose FILE]
"""

import argparse
import sys
from pathlib import Path

from vigilguard.checker import check, format_results
from vigilguard.license import is_product_licensed, prompt_activation

PRODUCT = "vigilguard"


def ensure_license():
    """Gate behind license. Exits if unlicensed."""
    if is_product_licensed(PRODUCT):
        return
    print()
    if not prompt_activation(PRODUCT):
        print()
        print("Purchase at: https://evey.cc/shop")
        print("Or redeem a voucher at: https://shop.evey.cc/redeem")
        sys.exit(1)


def cmd_check(args):
    ensure_license()
    compose = args.compose or find_compose()
    rules = args.rules or find_rules()

    if not Path(compose).exists():
        print(f"Error: compose file not found: {compose}", file=sys.stderr)
        sys.exit(1)
    if not Path(rules).exists():
        print(f"Error: rules file not found: {rules}", file=sys.stderr)
        print(f"Hint: run 'vigilguard init' to generate one", file=sys.stderr)
        sys.exit(1)

    results = check(compose, rules)
    print(format_results(results, args.format))

    failed = sum(1 for r in results if r.status == "fail")
    sys.exit(1 if failed > 0 else 0)


def cmd_init(args):
    """Generate a starter rules file from an existing docker-compose."""
    ensure_license()
    import yaml
    compose = args.compose or find_compose()
    if not Path(compose).exists():
        print(f"Error: compose file not found: {compose}", file=sys.stderr)
        sys.exit(1)

    data = yaml.safe_load(Path(compose).read_text())
    services = data.get("services", {})

    rules = {"version": 1, "rules": {}}

    # Global rules
    rules["rules"]["*"] = {
        "restart": {"required": True},
        "healthcheck": {"required": True},
    }

    # Per-service rules based on current config
    for name, config in services.items():
        service_rules = {}
        ports = config.get("ports", [])
        if ports:
            service_rules["ports"] = {"bind_host": "127.0.0.1"}
        env = config.get("environment", {})
        if isinstance(env, dict):
            for k, v in env.items():
                if "password" in k.lower() or "secret" in k.lower() or "key" in k.lower():
                    if not service_rules.get("environment"):
                        service_rules["environment"] = {}
                    service_rules["environment"][k] = {"not_empty": True}
        if service_rules:
            rules["rules"][name] = service_rules

    output = Path("vigilguard.yml")
    output.write_text(yaml.dump(rules, default_flow_style=False, sort_keys=False))
    print(f"Generated: {output} ({len(services)} services analyzed)")


def find_compose():
    for name in ["docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"]:
        if Path(name).exists():
            return name
    return "docker-compose.yml"


def find_rules():
    for name in ["vigilguard.yml", "vigilguard.yaml", ".vigilguard.yml"]:
        if Path(name).exists():
            return name
    return "vigilguard.yml"


def main():
    parser = argparse.ArgumentParser(description="VigilGuard — config drift detection for Docker Compose")
    sub = parser.add_subparsers(dest="command")

    check_p = sub.add_parser("check", help="Check compose against rules")
    check_p.add_argument("--compose", help="Path to docker-compose file")
    check_p.add_argument("--rules", help="Path to vigilguard rules file")
    check_p.add_argument("--format", choices=["table", "json", "github"], default="table")

    init_p = sub.add_parser("init", help="Generate starter rules from compose")
    init_p.add_argument("--compose", help="Path to docker-compose file")

    sub.add_parser("activate", help="Activate license on this device")

    args = parser.parse_args()

    if args.command == "check":
        cmd_check(args)
    elif args.command == "init":
        cmd_init(args)
    elif args.command == "activate":
        if not prompt_activation(PRODUCT):
            sys.exit(1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
