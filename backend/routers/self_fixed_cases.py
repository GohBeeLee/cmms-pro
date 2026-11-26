"""Public form for operators to record cases they repaired themselves."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db import get_db
from models import Asset, Priority, WorkOrder, WorkOrderPhoto, WorkOrderStatus, WorkOrderType
from photo_storage import save_photo
from routers.work_orders import _reconcile_gf_overlap
from websocket_manager import ws_manager
from wo_numbering import insert_with_unique_wo_number

router = APIRouter(prefix="/self-fixed-cases", tags=["self-fixed-cases"])


class SelfFixedPhoto(BaseModel):
    filename: str = Field(max_length=255)
    data: str = Field(max_length=220_000)
    size: int = 0


class SelfFixedCaseIn(BaseModel):
    asset_id: str
    operator_name: str = Field(min_length=1, max_length=120)
    problem: str = Field(min_length=1, max_length=3000)
    started_at: datetime
    fixed_at: datetime
    repair_methods: list[str] = Field(min_length=1, max_length=3)
    repair_details: str = Field(default="", max_length=2000)
    photos: list[SelfFixedPhoto] = Field(default_factory=list, max_length=2)


def _utc_naive(value: datetime) -> datetime:
    """Store submitted browser timestamps as naive UTC like existing work orders."""
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    # A timestamp without an offset is treated as Malaysia wall time.
    return value - timedelta(hours=8)


@router.post("/submit")
async def submit_self_fixed_case(body: SelfFixedCaseIn, db: AsyncSession = Depends(get_db)):
    operator = body.operator_name.strip()
    problem = body.problem.strip()
    repair_details = body.repair_details.strip()
    if not operator or not problem:
        raise HTTPException(422, "Please complete all required fields")
    allowed_methods = {"Temporary joint", "Change new fitting", "Change new tubing"}
    repair_methods = list(dict.fromkeys(body.repair_methods))
    if not repair_methods or any(method not in allowed_methods for method in repair_methods):
        raise HTTPException(422, "Select at least one valid repair option")
    try:
        asset_id = UUID(body.asset_id)
    except ValueError:
        raise HTTPException(422, "Select a valid machine")

    started_at = _utc_naive(body.started_at)
    fixed_at = _utc_naive(body.fixed_at)
    if fixed_at < started_at:
        raise HTTPException(422, "Fixed time must be the same as or later than the issue start time")
    if fixed_at > datetime.utcnow() + timedelta(minutes=5):
        raise HTTPException(422, "Fixed time cannot be in the future")
    if any(len(photo.data) > 220_000 for photo in body.photos):
        raise HTTPException(413, "Each compressed photo must be under about 160 KB. Please choose a smaller photo.")

    asset = (await db.execute(select(Asset).where(Asset.id == asset_id))).scalar_one_or_none()
    if not asset:
        raise HTTPException(404, "Machine not found")
    asset_name = asset.name
    title = f"[Self Fixed] {asset_name}"
    description = (
        "[OPERATOR SELF-FIXED CASE]\n"
        f"Submitted by  : {operator}\n"
        f"Machine location : {asset.location or 'No location set'}\n"
        f"Problem       : {problem}\n"
        f"Repair performed : {', '.join(repair_methods)}\n"
    )
    if repair_details:
        description += f"Repair details : {repair_details}\n"

    async def build(wo_number: str) -> WorkOrder:
        wo = WorkOrder(
            wo_number=wo_number,
            asset_id=asset_id,
            type=WorkOrderType.corrective,
            priority=Priority.medium,
            status=WorkOrderStatus.completed,
            title=title,
            description=description,
            created_at=started_at,
            completed_at=fixed_at,
            actual_hours=None,
            affected_downtime=True,
            held_hours=0,
            created_by=None,
        )
        db.add(wo)
        return wo

    wo = await insert_with_unique_wo_number(db, build, prefix="SF")
    await db.refresh(wo)
    for photo in body.photos[:3]:
        if not photo.data.startswith("data:image/"):
            continue
        saved = save_photo(photo.data, f"self-fixed/{wo.id}")
        if saved:
            db.add(WorkOrderPhoto(
                work_order_id=wo.id, kind="operator", filename=photo.filename,
                thumb_path=saved["thumb_path"], full_path=saved["full_path"],
            ))
    await db.flush()
    await _reconcile_gf_overlap(db)
    await ws_manager.broadcast_event("work_orders", "work_order.created", {
        "id": str(wo.id), "wo_number": wo.wo_number, "title": wo.title,
        "priority": Priority.medium.value, "status": WorkOrderStatus.completed.value,
        "self_fixed": True,
    })
    return {
        "success": True,
        "message": "Your self-fixed case has been recorded in the work order history.",
        "wo_number": wo.wo_number,
        "asset_name": asset_name,
    }
