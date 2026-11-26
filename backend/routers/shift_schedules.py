from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_user, require_roles
from db import get_db
from models import MonthlyShiftSchedule, User, UserRole

router = APIRouter(prefix="/shift-schedules", tags=["shift schedules"])


class ScheduleInput(BaseModel):
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)
    shift_start: str
    shift_end: str
    shift_count: int = Field(default=1, ge=1, le=2)
    shift1_rest1_start: str | None = "12:30"
    shift1_rest1_end: str | None = "13:30"
    shift1_rest2_start: str | None = None
    shift1_rest2_end: str | None = None
    shift2_start: str | None = None
    shift2_end: str | None = None
    shift2_rest1_start: str | None = None
    shift2_rest1_end: str | None = None
    shift2_rest2_start: str | None = None
    shift2_rest2_end: str | None = None
    operating_hours: float = Field(gt=0, le=1000)


def _validate_time(value: str) -> str:
    try:
        datetime.strptime(value, "%H:%M")
    except ValueError:
        raise HTTPException(422, "Shift times must use HH:MM format")
    return value


def _out(row):
    return {"year": row.year, "month": row.month, "shift_start": row.shift_start,
            "shift_end": row.shift_end, "shift_count": row.shift_count or 1,
            "shift1_rest1_start": row.shift1_rest1_start,
            "shift1_rest1_end": row.shift1_rest1_end,
            "shift1_rest2_start": row.shift1_rest2_start, "shift1_rest2_end": row.shift1_rest2_end,
            "shift2_start": row.shift2_start, "shift2_end": row.shift2_end,
            "shift2_rest1_start": row.shift2_rest1_start, "shift2_rest1_end": row.shift2_rest1_end,
            "shift2_rest2_start": row.shift2_rest2_start, "shift2_rest2_end": row.shift2_rest2_end,
            "operating_hours": row.operating_hours}


@router.get("")
async def list_schedules(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    rows = (await db.execute(select(MonthlyShiftSchedule).order_by(MonthlyShiftSchedule.year, MonthlyShiftSchedule.month))).scalars().all()
    return [_out(row) for row in rows]


@router.put("")
async def save_schedule(body: ScheduleInput, db: AsyncSession = Depends(get_db), _: User = Depends(require_roles(UserRole.admin, UserRole.manager))):
    fields = ["shift_start", "shift_end", "shift1_rest1_start", "shift1_rest1_end", "shift1_rest2_start", "shift1_rest2_end",
              "shift2_start", "shift2_end", "shift2_rest1_start", "shift2_rest1_end", "shift2_rest2_start", "shift2_rest2_end"]
    values = {name: (_validate_time(getattr(body, name)) if getattr(body, name) else None) for name in fields}
    if values["shift_start"] == values["shift_end"]:
        raise HTTPException(422, "Shift 1 start and end must be different")
    if body.shift_count == 2:
        if not values["shift2_start"] or not values["shift2_end"]:
            raise HTTPException(422, "Shift 2 start and end are required when two shifts are selected")
        if values["shift2_start"] == values["shift2_end"]:
            raise HTTPException(422, "Shift 2 start and end must be different")
    for n in (1, 2):
        if n == 2 and body.shift_count == 1:
            continue
        for rest_n in (1, 2):
            start_name, end_name = f"shift{n}_rest{rest_n}_start", f"shift{n}_rest{rest_n}_end"
            if bool(values[start_name]) != bool(values[end_name]):
                raise HTTPException(422, f"Enter both start and end for Shift {n} Rest {rest_n}, or leave both blank")
            if values[start_name] == values[end_name] and values[start_name]:
                raise HTTPException(422, f"Shift {n} Rest {rest_n} start and end must be different")
    row = (await db.execute(select(MonthlyShiftSchedule).where(
        MonthlyShiftSchedule.year == body.year, MonthlyShiftSchedule.month == body.month
    ))).scalar_one_or_none()
    if row is None:
        row = MonthlyShiftSchedule(year=body.year, month=body.month, operating_hours=body.operating_hours)
        db.add(row)
    row.shift_count = body.shift_count
    row.operating_hours = body.operating_hours
    for name, value in values.items():
        setattr(row, name, value)
    if body.shift_count == 1:
        for name in fields:
            if name.startswith("shift2_"):
                setattr(row, name, None)
    from routers.analysis import MONTHLY_SHIFT_SCHEDULES
    MONTHLY_SHIFT_SCHEDULES[(body.year, body.month)] = _out(row)
    return _out(row)
