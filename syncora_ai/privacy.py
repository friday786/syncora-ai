"""Pseudonymization: patient identifiers never reach the LLM provider.

Tool results are masked before they enter the prompt (``PATIENT_1``, ``MR_1`` ...). When the
model calls a tool with a token (e.g. ``WHERE MrNumber = 'MR_1'``) the real value is put back
before the call reaches the HMIS API, and the final answer is revealed (tokens -> real values)
only after the LLM is done. The mapping lives for one request only.
"""
from __future__ import annotations

import re
from typing import Any

# column name (lower case, no underscores) -> token prefix
PII_FIELDS: dict[str, str] = {
    "patientname": "PATIENT",
    "fullname": "PATIENT",
    "mrnumber": "MR",
    "mrno": "MR",
    "cnic": "CNIC",
    "phonenumber": "PHONE",
    "mobileno": "PHONE",
    "phone": "PHONE",
    "email": "EMAIL",
    "address": "ADDRESS",
    "fathername": "PERSON",
}

_TOKEN_RE = re.compile(r"\b(PATIENT|MR|CNIC|PHONE|EMAIL|ADDRESS|PERSON)_(\d+)\b")


def _key(column: str) -> str:
    return column.replace("_", "").replace(" ", "").lower()


class Pseudonymizer:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_token: dict[str, str] = {}
        self._counters: dict[str, int] = {}

    def token_for(self, prefix: str, value: str) -> str:
        key = (prefix, value)
        token = self._by_value.get(key)
        if token is None:
            n = self._counters.get(prefix, 0) + 1
            self._counters[prefix] = n
            token = f"{prefix}_{n}"
            self._by_value[key] = token
            self._by_token[token] = value
        return token

    def mask_row(self, row: dict[str, Any]) -> dict[str, Any]:
        if not self.enabled:
            return row
        out: dict[str, Any] = {}
        for col, val in row.items():
            prefix = PII_FIELDS.get(_key(col))
            if prefix and isinstance(val, str) and val.strip():
                out[col] = self.token_for(prefix, val.strip())
            else:
                out[col] = val
        return out

    def mask_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self.mask_row(r) for r in rows]

    def reveal(self, text: str) -> str:
        """Tokens -> real values (for the final answer and for tool arguments)."""
        if not self.enabled or not text or not self._by_token:
            return text
        return _TOKEN_RE.sub(lambda m: self._by_token.get(m.group(0), m.group(0)), text)

    def reveal_args(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.reveal(value)
        if isinstance(value, list):
            return [self.reveal_args(v) for v in value]
        if isinstance(value, dict):
            return {k: self.reveal_args(v) for k, v in value.items()}
        return value
