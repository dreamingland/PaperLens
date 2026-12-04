from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from app.db import get_db
from app.services.ccf import field_meta

router = APIRouter(prefix="/venues", tags=["venues"])


@router.get("")
def list_venues(conn: sqlite3.Connection = Depends(get_db)) -> list[dict]:
    rows = conn.execute(
        """
        SELECT v.id, v.name, v.year, v.display_order, v.color,
               v.field, v.ccf_rank,
               COUNT(p.id) AS total,
               SUM(CASE WHEN p.relevance = 'core' THEN 1 ELSE 0 END) AS core,
               SUM(CASE WHEN p.relevance = 'boundary' THEN 1 ELSE 0 END) AS boundary,
               SUM(CASE WHEN p.relevance = 'demo' THEN 1 ELSE 0 END) AS demo,
               SUM(CASE WHEN p.is_recommended = 1 THEN 1 ELSE 0 END) AS recommended,
               SUM(CASE WHEN p.pdf_status = 'local' THEN 1 ELSE 0 END) AS local_pdf,
               (SELECT COUNT(*) FROM guides g JOIN papers p2 ON p2.id = g.paper_id
                 WHERE p2.venue_id = v.id AND g.status = 'ready' AND g.is_current = 1) AS guides,
               (SELECT COUNT(*) FROM notes n JOIN papers p2 ON p2.id = n.paper_id
                 WHERE p2.venue_id = v.id AND length(trim(n.content_md)) > 0) AS notes
        FROM venues v
        LEFT JOIN papers p ON p.venue_id = v.id
        GROUP BY v.id
        ORDER BY v.display_order, v.year DESC
        """
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["display_name"] = f"{item['name']} {item['year']}"
        meta = field_meta(item.get("field"))
        item["field"] = meta.slug
        item["field_label"] = meta.label
        item["field_full"] = meta.name
        item["field_order"] = meta.order
        for key in ("core", "boundary", "demo", "recommended", "local_pdf", "guides", "notes"):
            item[key] = item[key] or 0
        result.append(item)
    return result
