"""Byte-frozen canonical TOML encoding for the remote protocol.

TomlPayload transport text and TomlValue remote-state encoding are hashed
byte-for-byte (payload_hash / content_hash) and re-validated by every client
version after download. Changing any byte here is a protocol change: new
clients would reject payloads uploaded by older versions. Do not unify this
encoder with local file rendering (aikito.toml_edit); the duplication is
intentional. Any evolution requires an encoding version bump and a migration
plan.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from datetime import date, time
from typing import Any


def _canonical_key(key: str) -> str:
    is_bare = all(c.isalnum() or c in ("_", "-") for c in key) if key else False
    if is_bare:
        return key
    return json.dumps(key, ensure_ascii=False)


def _canonical_scalar(val: Any) -> str:
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    elif isinstance(val, bool):
        return "true" if val else "false"
    elif isinstance(val, (int, float)):
        return str(val)
    elif isinstance(val, list):
        items = [_canonical_scalar(x) for x in val]
        return f"[{', '.join(items)}]"
    elif isinstance(val, dict):
        pairs = []
        for k in sorted(val.keys()):
            k_repr = _canonical_key(str(k))
            v_repr = _canonical_scalar(val[k])
            pairs.append(f"{k_repr} = {v_repr}")
        return f"{{ {', '.join(pairs)} }}"
    else:
        return json.dumps(str(val), ensure_ascii=False)


def canonical_value(value: object) -> str:
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(canonical_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(
                f"{_canonical_key(key)} = {canonical_value(item)}"
                for key, item in value.items()
            )
            + " }"
        )
    return _canonical_scalar(value)


@dataclass(frozen=True, eq=False)
class TomlValue:
    """A field's actual key components and typed value, independent of files."""

    path: tuple[str, ...]
    value: object

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TomlValue) and self.encode() == other.encode()

    def encode(self) -> dict:
        return {
            "path": list(self.path),
            "toml": f"value = {canonical_value(self.value)}\n",
        }

    @classmethod
    def decode(cls, raw: object) -> TomlValue:
        if (
            not isinstance(raw, dict)
            or not isinstance(raw.get("path"), list)
            or not raw["path"]
            or any(not isinstance(key, str) for key in raw["path"])
            or not isinstance(raw.get("toml"), str)
        ):
            raise ValueError("Invalid TOML resource value")
        parsed = tomllib.loads(raw["toml"])
        if set(parsed) != {"value"}:
            raise ValueError("Invalid TOML resource value")
        return cls(tuple(raw["path"]), parsed["value"])
