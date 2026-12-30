"""Version-bound exports for local users. Serialize only authorized, visible records."""

import base64
import csv
from datetime import date, datetime
import io
import json
import re
import zipfile
from typing import Literal
from xml.sax.saxutils import escape
import pandas as pd
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from . import center_rights, jobs
from .center_api import observations

router = APIRouter(prefix="/center/browser")


class Export(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stream: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    version: str = Field(pattern="^[0-9a-f]{32}$")
    at: datetime
    start: date | None = None
    end: date | None = None
    q: str = Field("", max_length=128)
    sort: str = Field("", max_length=160)
    size: int = 100
    page: int = Field(0, ge=0, le=10000000)
    format: Literal["csv", "json", "parquet", "xlsx"]
    batch: bool = False


def cell(v):
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return v


def csv_value(v):
    v = cell(v)
    if isinstance(v, str) and (
        v.lstrip().startswith(("=", "+", "-", "@")) or v.startswith(("\t", "\r", "\n"))
    ):
        return "'" + v
    return v


def excel(rows):
    # Inline strings are never formulas. Keep large numeric identifiers exact.
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"

    def value(v):
        if v is None:
            return "<c/>"
        if type(v) in (float, int) and len(str(v)) <= 15:
            return f"<c><v>{v}</v></c>"
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(cell(v)))
        if len(text) > 32767:
            raise HTTPException(422, "单元格过长，请选择 JSON 或 Parquet")
        return (
            '<c t="inlineStr"><is><t xml:space="preserve">'
            + escape(text)
            + "</t></is></c>"
        )

    keys = list(rows[0])
    sheet = "".join(
        "<row>" + "".join(value(v) for v in row) + "</row>"
        for row in [keys, *[[r.get(k) for k in keys] for r in rows]]
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        )
        z.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name="数据" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{main}"><sheetData>{sheet}</sheetData></worksheet>',
        )
    return buf.getvalue()


@router.post("/export")
def export(body: Export):
    with jobs.connect() as db:
        source = jobs.sql(
            db,
            "select provider from center_parts where id=? and stream=? and revision=?",
            (body.version, body.stream, body.revision),
        ).fetchone()
    if not source:
        raise HTTPException(409, "版本已变化，请刷新数据")
    try:
        center_rights.require([source["provider"]])
    except ValueError as exc:
        raise HTTPException(403, "数据源未确认本地使用与留存授权，无法导出") from exc
    result = observations(
        stream=body.stream,
        revision=body.revision,
        at=body.at,
        q=body.q,
        start=body.start,
        end=body.end,
        sort=body.sort,
        page=body.page,
        size=body.size,
    )
    if result["manifest"]["id"] != body.version:
        raise HTTPException(409, "导出版本不一致")
    rows = result["items"]
    if not rows:
        raise HTTPException(422, "查询无记录")
    if body.format == "parquet":
        payload = pd.DataFrame(rows).to_parquet(index=False)
    elif body.format == "xlsx":
        payload = excel(rows)
    elif body.format == "json":
        payload = json.dumps(rows, ensure_ascii=False, allow_nan=False).encode()
    else:
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        keys = list(rows[0])
        if not body.batch or body.page == 0:
            writer.writerow([csv_value(k) for k in keys])
        for row in rows:
            writer.writerow([csv_value(row.get(k)) for k in keys])
        payload = buf.getvalue().encode(
            "utf-8" if body.batch and body.page else "utf-8-sig"
        )
    return dict(
        data=base64.b64encode(payload).decode("ascii"),
        total=result["total"],
        count=len(rows),
    )
