from __future__ import annotations

from datetime import UTC, datetime

# Single canonical timestamp format for the whole database: UTC with a "Z"
# suffix, matching every DDL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')).
# Never use datetime.isoformat() for stored values — its "+00:00" suffix
# breaks lexicographic comparisons against "Z"-suffixed strings.


def iso_z(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now_iso() -> str:
    return iso_z(datetime.now(UTC))
