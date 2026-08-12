"""Storyboard XLSX export (spec v0.8 §3).

One sub-project's storyboard as a single-sheet .xlsx that Yoru can open in
WPS/Excel, filter, and mark up. The column order and the twelve Chinese
headers are locked in ``COLUMN_SPEC`` — tests snapshot both so they cannot
drift silently. Status is written out as Chinese words, not the raw enum,
so the sheet reads on its own; a printed sheet on set is what she carries.

Kept deliberately separate from ``studio.storyboard`` — that module is the
CRUD contract everything else in the app leans on, and adding a document
generator to it would pull openpyxl into every import path that never
needs it. The one shared reference is the ``_SHOT_SELECT`` snippet, which
we redeclare here rather than import so a change to the CRUD query cannot
silently reshape the export without a failing test in this file.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from studio.db import Database
from studio.storyboard import (
    SHOT_STATUSES,
    StoryboardError,
    WORKSPACE_ID,
)


# The five DDL CHECK values → their PRD 7.2 Chinese labels. Mirrors
# frontend/src/storyboardLabels.ts::SHOT_STATUS_LABELS by convention (spec
# §1 accepts the 11-label duplication until a third consumer appears). The
# tuple below asserts every enum value is mapped; a future 6th status has
# to add its Chinese here or the assertion trips at import time.
SHOT_STATUS_ZH: dict[str, str] = {
    "pending": "未拍",
    "done": "完成",
    "retake": "需补拍",
    "failed": "失败",
    "cancelled": "取消",
}
assert set(SHOT_STATUS_ZH) == set(SHOT_STATUSES), (
    "SHOT_STATUS_ZH is out of sync with storyboard.SHOT_STATUSES"
)


# Column order = sheet column order. `wrap` widens the row height for the
# two long text columns; `width` is an openpyxl column-width value (roughly
# character units at the default font). No colors, no theme — the sheet is
# meant to be reformatted downstream if she wants.
COLUMN_SPEC: list[dict[str, Any]] = [
    {"key": "index", "header": "序号", "width": 6},
    {"key": "description", "header": "画面描述", "width": 42, "wrap": True},
    {"key": "shot_size", "header": "景别", "width": 10},
    {"key": "camera_position", "header": "机位", "width": 10},
    {"key": "movement", "header": "运动", "width": 12},
    {"key": "equipment", "header": "设备", "width": 20},
    {"key": "location", "header": "地点", "width": 18},
    {"key": "props", "header": "道具", "width": 16},
    {"key": "sound", "header": "声音", "width": 14},
    {"key": "shot_status", "header": "状态", "width": 8},
    {"key": "field_note", "header": "现场备注", "width": 32, "wrap": True},
    {"key": "image_count", "header": "参考图数", "width": 10},
]


# Redeclared, not imported, so a change to storyboard._SHOT_SELECT cannot
# silently reshape the exported columns. The reference-image count rides on
# every row (spec §3: 「参考图数」 is a number, one-shot never embeds images).
_SHOT_QUERY = """
    SELECT t.*,
           (SELECT COUNT(*) FROM attachments a
             WHERE a.storyboard_shot_id = t.id
               AND a.kind = 'uploaded' AND a.deleted_at IS NULL)
             AS image_count
    FROM storyboard_shots t
    JOIN sub_projects s
      ON s.id = t.sub_project_id AND s.deleted_at IS NULL
    JOIN mother_projects m
      ON m.id = s.mother_project_id AND m.deleted_at IS NULL
    WHERE t.sub_project_id = ? AND t.workspace_id = ?
    ORDER BY t.sort_order ASC, t.id ASC
"""


def _sub_row(connection, sub_id: int) -> Any:
    # A soft-deleted mother hides its sub-projects entirely — same rule the
    # storyboard CRUD's ``_get_sub_row`` enforces. Return the whole row so
    # the caller can name the file after ``sub_projects.name``.
    row = connection.execute(
        """
        SELECT s.id, s.name FROM sub_projects s
        JOIN mother_projects m ON m.id = s.mother_project_id
        WHERE s.id = ? AND s.workspace_id = ?
          AND s.deleted_at IS NULL AND m.deleted_at IS NULL
        """,
        (sub_id, WORKSPACE_ID),
    ).fetchone()
    if row is None:
        raise StoryboardError(404, "sub-project not found")
    return row


def _cell_value(row: Any, key: str, index: int) -> Any:
    if key == "index":
        return index
    if key == "shot_status":
        return SHOT_STATUS_ZH[row["shot_status"]]
    if key == "image_count":
        return int(row["image_count"])
    value = row[key]
    # NULL fields become empty cells (openpyxl leaves the cell blank when
    # value is None, and reads it back as None too — the sheet prints as
    # empty either way, but the round-trip stays consistent, so tests do not
    # need to special-case an empty-string vs blank distinction).
    return value


def _make_filename(sub_name: str, now: datetime | None = None) -> str:
    """Compose ``分镜表-<sub_name>-<YYYYMMDD>.xlsx``.

    The sub-project name is used verbatim: this filename only ever lands in
    a Content-Disposition header (RFC 5987 encoded there), never on the
    server's filesystem, so it needs no sanitization. ``now`` is a hook the
    tests use; production always passes ``None`` and reads UTC.
    """
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d")
    return f"分镜表-{sub_name}-{stamp}.xlsx"


def build_storyboard_xlsx(
    database: Database,
    sub_id: int,
    *,
    now: datetime | None = None,
) -> tuple[bytes, str]:
    """Build one sub-project's storyboard as an .xlsx.

    Returns the workbook's raw bytes and the RFC-5987-ready filename. A
    missing or soft-deleted sub-project raises ``StoryboardError(404)``. A
    zero-shot storyboard returns a header-only sheet (spec §3 空分镜) — the
    entry point in the frontend hides the button in that case, so this
    only ever happens if someone hits the URL directly.
    """
    with database.connect() as connection:
        sub = _sub_row(connection, sub_id)
        rows = connection.execute(_SHOT_QUERY, (sub_id, WORKSPACE_ID)).fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "storyboard"

    # Row 1: headers. openpyxl indexes are 1-based.
    for column_index, spec in enumerate(COLUMN_SPEC, start=1):
        cell = sheet.cell(row=1, column=column_index, value=spec["header"])
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        sheet.column_dimensions[get_column_letter(column_index)].width = float(
            spec["width"]
        )

    # Data rows.
    for offset, row in enumerate(rows, start=1):
        excel_row = offset + 1  # header takes row 1
        for column_index, spec in enumerate(COLUMN_SPEC, start=1):
            value = _cell_value(row, spec["key"], offset)
            cell = sheet.cell(row=excel_row, column=column_index, value=value)
            cell.alignment = Alignment(
                vertical="top", wrap_text=bool(spec.get("wrap"))
            )

    # Freeze row 1 so the header stays put while scrolling.
    sheet.freeze_panes = "A2"

    # Auto filter always covers the header + one row underneath even when the
    # storyboard is empty: openpyxl accepts "A1:L1", but WPS ignores a filter
    # that spans a single header row. Widen to at least one data row's worth
    # so the dropdowns render on the freshly created sheet.
    last_column = get_column_letter(len(COLUMN_SPEC))
    data_row_count = len(rows)
    filter_last_row = max(data_row_count + 1, 2)
    sheet.auto_filter.ref = f"A1:{last_column}{filter_last_row}"

    # Serialize.
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue(), _make_filename(sub["name"], now=now)
