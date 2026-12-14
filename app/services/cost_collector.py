
import os
from datetime import date, timedelta
from decimal import Decimal

import boto3
from sqlalchemy.dialects.postgresql import insert

from app.database import SessionLocal
from app.models import CostSnapshot


def collect_daily_costs(days: int = 30) -> int:
    if not 1 <= days <= 90:
        raise ValueError("days must be between 1 and 90")

    region = os.getenv("AWS_REGION", "ap-south-1")
    ce = boto3.client("ce", region_name="us-east-1")

    today = date.today()
    start = today - timedelta(days=days)

    response = ce.get_cost_and_usage(
        TimePeriod={
            "Start": start.isoformat(),
            "End": today.isoformat(),
        },
        Granularity="DAILY",
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
    )

    account_id = boto3.client(
        "sts", region_name=region
    ).get_caller_identity()["Account"]

    records = []

    for result in response["ResultsByTime"]:
        usage_date = date.fromisoformat(result["TimePeriod"]["Start"])

        for group in result.get("Groups", []):
            service = group["Keys"][0]
            metric = group["Metrics"]["UnblendedCost"]
            amount = Decimal(metric["Amount"])
            currency = metric["Unit"]

            records.append({
                "cloud_provider": "aws",
                "account_id": account_id,
                "service": service,
                "usage_date": usage_date,
                "amount": amount,
                "currency": currency,
            })

    if not records:
        print("No grouped cost records returned by Cost Explorer")
        return 0

    with SessionLocal() as db:
        statement = insert(CostSnapshot).values(records)
        statement = statement.on_conflict_do_update(
            constraint="uq_cost_snapshot_daily_service",
            set_={
                "amount": statement.excluded.amount,
            },
        )
        db.execute(statement)
        db.commit()

    print(f"Processed {len(records)} AWS cost snapshots")
    return len(records)


if __name__ == "__main__":
    count = collect_daily_costs()
    print(f"Collection complete: {count} records processed")

