
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import CostSnapshot


def get_cost_history(db: Session, days: int = 30):
    if not 1 <= days <= 365:
        raise ValueError("days must be between 1 and 365")

    start_date = date.today() - timedelta(days=days - 1)

    usage_day = func.date(CostSnapshot.usage_date).label("usage_date")
    total_cost = func.sum(CostSnapshot.amount).label("total_cost")

    statement = (
        select(
            usage_day,
            CostSnapshot.currency,
            total_cost,
        )
        .where(CostSnapshot.usage_date >= start_date)
        .group_by(usage_day, CostSnapshot.currency)
        .order_by(usage_day)
    )

    return [
        {
            "date": str(row.usage_date),
            "currency": row.currency,
            "total_cost": float(row.total_cost),
        }
        for row in db.execute(statement)
    ]


def get_service_costs(db: Session, days: int = 30):
    if not 1 <= days <= 365:
        raise ValueError("days must be between 1 and 365")

    start_date = date.today() - timedelta(days=days - 1)

    statement = (
        select(
            CostSnapshot.service,
            CostSnapshot.currency,
            func.sum(CostSnapshot.amount).label("total_cost"),
        )
        .where(CostSnapshot.usage_date >= start_date)
        .group_by(CostSnapshot.service, CostSnapshot.currency)
        .order_by(func.sum(CostSnapshot.amount).desc())
    )

    return [
        {
            "service": row.service,
            "currency": row.currency,
            "total_cost": float(row.total_cost),
        }
        for row in db.execute(statement)
    ]


def get_cost_summary(db: Session):
    statement = select(
        CostSnapshot.currency,
        func.sum(CostSnapshot.amount).label("total_cost"),
        func.min(CostSnapshot.usage_date).label("first_date"),
        func.max(CostSnapshot.usage_date).label("last_date"),
        func.count().label("record_count"),
    ).group_by(CostSnapshot.currency)

    return [
        {
            "currency": row.currency,
            "total_cost": float(row.total_cost),
            "first_date": str(row.first_date) if row.first_date else None,
            "last_date": str(row.last_date) if row.last_date else None,
            "record_count": row.record_count,
        }
        for row in db.execute(statement)
    ]

