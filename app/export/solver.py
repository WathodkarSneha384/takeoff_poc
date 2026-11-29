"""Hand-off to Solver.

The takeoff tool is built separately from Solver (Purplescape owns Solver). The contract
between them is this JSON payload; agree its shape with Purplescape and version it.
"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

from app.config import settings
from app.models import Project, TakeoffItem

from app.takeoff.hold import is_held  # noqa: E402

SCHEMA_VERSION = "takeoff.v1"


def build_payload(project: Project, summary: dict, items: list[TakeoffItem], pdf_url: str = "", xlsx_url: str = "") -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tender": {"ref": project.tender_ref, "name": project.name, "client": project.client},
        "categories": summary["categories"],
        "floors": summary["floors"],
        "grand_totals": summary["grand_totals"],
        "items": [
            {"id": it.id, "floor": it.floor, "category": it.category, "mark": it.element_ref, "size": it.size,
             "quantity": it.quantity, "unit": it.unit, "basis": it.basis, "status": it.status}
            for it in items if it.status != "rejected" and not (it.evidence or {}).get("warning")
            and (it.evidence or {}).get("include", True)
            and not ((it.evidence or {}).get("exception") and it.status != "approved")
            and not is_held(it)
        ],
        "held_for_review": [{"id": it.id, "floor": it.floor, "category": it.category, "quantity": it.quantity,
                             "unit": it.unit} for it in items if is_held(it)],
        "attachments": {"pdf": pdf_url, "xlsx": xlsx_url},
    }


def push_to_solver(payload: dict) -> dict:
    if not settings.solver_webhook:
        return {"pushed": False, "reason": "SOLVER_WEBHOOK_URL not set; payload returned only"}
    r = httpx.post(settings.solver_webhook, json=payload, timeout=60,
                   headers={"Authorization": f"Bearer {settings.solver_token}"} if settings.solver_token else {})
    r.raise_for_status()
    return {"pushed": True, "status_code": r.status_code}
