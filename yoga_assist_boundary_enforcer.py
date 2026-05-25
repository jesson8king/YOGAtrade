#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fail-closed boundary checks for manual-only production assist."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, TypedDict

from yoga_assist_signal_bus import validate_assist_signal


SCHEMA_VERSION = "assist_boundary_manifest_v1"
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parent / "yoga_assist_manifest.json"
FORBIDDEN_IMPORT_TOKENS = (
    "submit_order",
    "order_router",
    "broker_route",
    "broker_order",
)
FORBIDDEN_ACTION_FIELD_PATTERNS = (
    '"action": "BUY"',
    '"action": "SELL"',
    "'action': 'BUY'",
    "'action': 'SELL'",
    '"trade_action": "BUY"',
    '"trade_action": "SELL"',
    "'trade_action': 'BUY'",
    "'trade_action': 'SELL'",
)


class BoundaryValidation(TypedDict):
    ok: bool
    errors: list[str]


def load_manifest(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise TypeError(f"manifest root must be object: {path}")
    return payload


def validate_manifest(manifest: dict[str, Any]) -> BoundaryValidation:
    errors: list[str] = []
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"unsupported_schema_version:{manifest.get('schema_version')}")
    modules = manifest.get("modules")
    if not isinstance(modules, dict) or not modules:
        errors.append("modules_must_be_non_empty_object")
        return {"ok": False, "errors": errors}
    for module_name, module_config in modules.items():
        if not isinstance(module_config, dict):
            errors.append(f"module_config_must_be_object:{module_name}")
            continue
        allowed_actions = module_config.get("allowed_action_classes")
        if not isinstance(allowed_actions, list) or not allowed_actions:
            errors.append(f"allowed_action_classes_missing:{module_name}")
        for action in allowed_actions if isinstance(allowed_actions, list) else []:
            if str(action) in {"BUY", "SELL", "AUTO_PASS", "AUTO_REJECT"}:
                errors.append(f"forbidden_allowed_action:{module_name}:{action}")
        if bool(module_config.get("may_route_to_broker")):
            errors.append(f"broker_route_forbidden:{module_name}")
    return {"ok": not errors, "errors": errors}


def validate_signal_against_manifest(signal: dict[str, Any], manifest: dict[str, Any]) -> BoundaryValidation:
    errors: list[str] = []
    signal_validation = validate_assist_signal(signal)
    errors.extend(signal_validation["errors"])
    modules = manifest.get("modules")
    if not isinstance(modules, dict):
        errors.append("manifest_modules_missing")
        return {"ok": False, "errors": errors}
    module_name = str(signal.get("module", ""))
    module_config = modules.get(module_name)
    if not isinstance(module_config, dict):
        errors.append(f"module_not_in_manifest:{module_name}")
        return {"ok": False, "errors": errors}
    action_class = str(signal.get("action_class", ""))
    allowed_actions = module_config.get("allowed_action_classes")
    if isinstance(allowed_actions, list) and action_class not in {str(item) for item in allowed_actions}:
        errors.append(f"action_not_allowed_for_module:{module_name}:{action_class}")
    if str(signal.get("shadow_or_assist", "")) == "assist" and not bool(module_config.get("may_emit_assist")):
        errors.append(f"module_may_not_emit_assist:{module_name}")
    return {"ok": not errors, "errors": errors}


def scan_file_for_forbidden_imports(path: Path) -> BoundaryValidation:
    errors: list[str] = []
    text = path.read_text(encoding="utf-8")
    for token in FORBIDDEN_IMPORT_TOKENS:
        if token in text:
            errors.append(f"forbidden_import_token:{path.name}:{token}")
    for pattern in FORBIDDEN_ACTION_FIELD_PATTERNS:
        if pattern in text:
            errors.append(f"forbidden_action_field:{path.name}:{pattern}")
    return {"ok": not errors, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate manual-only production assist boundaries.")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    parser.add_argument("--scan", action="append", default=[])
    args = parser.parse_args()
    manifest = load_manifest(Path(args.manifest))
    errors: list[str] = []
    errors.extend(validate_manifest(manifest)["errors"])
    for scan_path in args.scan:
        errors.extend(scan_file_for_forbidden_imports(Path(scan_path))["errors"])
    print(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
