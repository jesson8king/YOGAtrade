#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared read-only contract checks for TATA high-conviction artifacts."""

from __future__ import annotations

from typing import Any


JsonObject = dict[str, Any]

FORBIDDEN_FIELD_NAMES = {
    "action",
    "auto_pass",
    "auto_reject",
    "buy",
    "sell",
    "trade_action",
    "order",
    "order_id",
    "order_price",
    "order_qty",
    "position_size",
    "trade_instruction",
    "broker_route",
    "broker_action",
}
FORBIDDEN_STRING_VALUES = {
    "AI_GATE_PASS",
    "ALLOW_PUSH",
    "BUY",
    "SELL",
    "AUTO_PASS",
    "AUTO_REJECT",
    "ORDER",
    "BROKER_ACTION",
    "PASS",
}
MUST_BE_FALSE_FIELDS = {
    "alert_allowed",
    "auto_trade_eligible",
    "broker_action_allowed",
    "trading_chain_connected",
    "production_push_changed",
    "trading_instruction_generated",
    "push",
    "push_allowed",
    "send_push",
    "main_push_allowed",
    "broker_route_allowed",
    "ai_gate_pass",
    "promotion_allowed",
}
FORBIDDEN_PASS_KEY_FRAGMENTS = {
    "ai_gate",
    "ai_gate_decision",
    "gate_decision",
}
FORBIDDEN_PASS_VALUES = {
    "allow",
    "allowed",
    "auto_pass",
    "pass",
}


class HighConvictionContractError(ValueError):
    """Raised when a high-conviction artifact violates the read-only contract."""


def collect_no_trading_payload_errors(payload: Any, path: str) -> list[str]:
    errors: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_text = str(key)
            key_path = f"{path}.{key_text}" if path else key_text
            normalized_key = key_text.strip().lower()
            if normalized_key in FORBIDDEN_FIELD_NAMES:
                errors.append(f"forbidden_field:{key_path}")
            if normalized_key in MUST_BE_FALSE_FIELDS and value is not False:
                errors.append(f"field_must_be_false:{key_path}:{value!r}")
            if normalized_key == "prediction_success_claimed" and value is True:
                errors.append(f"prediction_success_claimed_must_not_be_true:{key_path}")
            if normalized_key == "ai_gate" and str(value).lower() == "pass":
                errors.append(f"forbidden_ai_gate_pass:{key_path}")
            if any(fragment in normalized_key for fragment in FORBIDDEN_PASS_KEY_FRAGMENTS):
                if isinstance(value, str) and value.strip().lower() in FORBIDDEN_PASS_VALUES:
                    errors.append(f"forbidden_pass_gate_value:{key_path}:{value!r}")
            errors.extend(collect_no_trading_payload_errors(value, key_path))
        return errors
    if isinstance(payload, list):
        for index, value in enumerate(payload):
            errors.extend(collect_no_trading_payload_errors(value, f"{path}[{index}]"))
        return errors
    if isinstance(payload, str):
        stripped = payload.strip().upper()
        if stripped in FORBIDDEN_STRING_VALUES:
            errors.append(f"forbidden_value:{path}:{stripped}")
    return errors


def validate_no_trading_payload(payload: JsonObject) -> None:
    errors = collect_no_trading_payload_errors(payload, "")
    if errors:
        raise HighConvictionContractError(f"forbidden trading payload detected: errors={errors[:20]}")
