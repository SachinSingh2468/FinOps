
import hmac
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

import boto3
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from starlette.staticfiles import StaticFiles


from app.database import get_db, SessionLocal
from app.services.cost_queries import (
    get_cost_history,
    get_service_costs,
    get_cost_summary,
)

from sqlalchemy import select, desc
from sqlalchemy.orm import Session
from fastapi import Query
from app.models import ActionAuditLog

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("finops")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
REGION = os.getenv("AWS_REGION", "ap-south-1")
USERNAME = os.getenv("FINOPS_USERNAME", "")
PASSWORD = os.getenv("FINOPS_PASSWORD", "")
WRITE_ENABLED = (
    os.getenv("FINOPS_ENABLE_WRITE_ACTIONS", "false").lower()
    == "true"
)

app = FastAPI(title="Centralized FinOps", version="0.1.0")
security = HTTPBasic()

app.mount(
    "/static",
    StaticFiles(directory=os.path.join(APP_DIR, "static")),
    name="static",
)


def authenticate(
    credentials: HTTPBasicCredentials = Depends(security),
):
    if not USERNAME or not PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="Dashboard credentials are not configured",
        )

    valid_user = hmac.compare_digest(
        credentials.username.encode(), USERNAME.encode()
    )
    valid_password = hmac.compare_digest(
        credentials.password.encode(), PASSWORD.encode()
    )

    if not (valid_user and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

    return credentials.username


def aws_client(service: str, region: str = REGION):
    # Uses the EC2 instance profile through boto3's credential chain.
    # Do not hardcode AWS access keys.
    return boto3.client(service, region_name=region)


def translate_aws_error(exc: Exception):
    logger.exception("AWS operation failed")

    if isinstance(exc, NoCredentialsError):
        return HTTPException(
            503, "AWS credentials unavailable; check the EC2 IAM role"
        )

    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get(
            "Code", "AWSClientError"
        )

        if code in (
            "AccessDenied",
            "AccessDeniedException",
            "UnauthorizedOperation",
        ):
            return HTTPException(
                403, f"AWS denied the operation: {code}"
            )

        return HTTPException(
            502, f"AWS API error: {code}"
        )

    if isinstance(exc, BotoCoreError):
        return HTTPException(
            502, "Could not reach AWS APIs"
        )

    return HTTPException(500, "Unexpected server error")


@app.get("/", include_in_schema=False)
def dashboard(user: str = Depends(authenticate)):
    return FileResponse(
        os.path.join(APP_DIR, "static", "index.html")
    )


@app.get("/api/health")
def health(user: str = Depends(authenticate)):
    return {
        "status": "ok",
        "region": REGION,
        "write_enabled": WRITE_ENABLED,
    }


@app.get("/api/resources")
def resources(user: str = Depends(authenticate)):
    try:
        ec2 = aws_client("ec2")
        paginator = ec2.get_paginator("describe_instances")
        items = []

        for page in paginator.paginate():
            for reservation in page.get("Reservations", []):
                for instance in reservation.get("Instances", []):
                    tags = {
                        tag["Key"]: tag["Value"]
                        for tag in instance.get("Tags", [])
                    }

                    launch_time = instance.get("LaunchTime")

                    items.append({
                        "id": instance["InstanceId"],
                        "name": tags.get("Name", ""),
                        "state": instance.get(
                            "State", {}
                        ).get("Name", "unknown"),
                        "type": instance.get(
                            "InstanceType", "unknown"
                        ),
                        "region": REGION,
                        "az": instance.get(
                            "Placement", {}
                        ).get("AvailabilityZone", ""),
                        "launch_time": (
                            launch_time.isoformat()
                            if launch_time else None
                        ),
                        "private_ip": instance.get(
                            "PrivateIpAddress"
                        ),
                        "public_ip": instance.get(
                            "PublicIpAddress"
                        ),
                        "environment": tags.get(
                            "Environment", "untagged"
                        ),
                        "managed": (
                            tags.get("FinOpsManaged", "").lower()
                            == "true"
                        ),
                    })

        return {
            "items": items,
            "count": len(items),
            "region": REGION,
            "fetched_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

    except Exception as exc:
        raise translate_aws_error(exc)


@app.get("/api/cost")
def cost_summary(user: str = Depends(authenticate)):
    # Cost Explorer API requests use us-east-1.
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=30)

    try:
        ce = aws_client("ce", "us-east-1")

        response = ce.get_cost_and_usage(
            TimePeriod={
                "Start": start.isoformat(),
                "End": end.isoformat(),
            },
            Granularity="DAILY",
            Metrics=["UnblendedCost"],
            GroupBy=[
                {"Type": "DIMENSION", "Key": "SERVICE"}
            ],
        )

        service_totals = {}
        daily_totals = []
        total = 0.0

        for period in response.get("ResultsByTime", []):
            daily_amount = 0.0

            for group in period.get("Groups", []):
                amount = float(
                    group["Metrics"]["UnblendedCost"]["Amount"]
                )
                service = group["Keys"][0]
                service_totals[service] = (
                    service_totals.get(service, 0.0) + amount
                )
                daily_amount += amount

            total += daily_amount

            daily_totals.append({
                "date": period["TimePeriod"]["Start"],
                "amount": round(daily_amount, 2),
            })

        services = sorted(
            [
                {"service": name, "amount": round(amount, 2)}
                for name, amount in service_totals.items()
            ],
            key=lambda item: item["amount"],
            reverse=True,
        )[:10]

        return {
            "currency": "USD",
            "period_start": start.isoformat(),
            "period_end_exclusive": end.isoformat(),
            "total": round(total, 2),
            "services": services,
            "daily": daily_totals,
            "fetched_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "note": "AWS billing data is delayed, not real-time.",
        }

    except Exception as exc:
        raise translate_aws_error(exc)

    
@app.get("/api/cost/history")
def cost_history(
    days: int = 30,
    user: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    if not 1 <= days <= 365:
        raise HTTPException(
            status_code=400,
            detail="days must be between 1 and 365",
        )

    return {
        "days": days,
        "data": get_cost_history(db, days),
    }


@app.get("/api/cost/services")
def cost_by_service(
    days: int = 30,
    user: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    if not 1 <= days <= 365:
        raise HTTPException(
            status_code=400,
            detail="days must be between 1 and 365",
        )

    return {
        "days": days,
        "data": get_service_costs(db, days),
    }


@app.get("/api/cost/summary")
def database_cost_summary(
    user: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    return {
        "data": get_cost_summary(db),
    }

@app.get("/api/metrics/{instance_id}")
def cpu_metrics(
    instance_id: str,
    user: str = Depends(authenticate),
):
    if not re.fullmatch(r"i-[0-9a-fA-F]{8,17}", instance_id):
        raise HTTPException(400, "Invalid EC2 instance ID")

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=3)

    try:
        cw = aws_client("cloudwatch")

        response = cw.get_metric_statistics(
            Namespace="AWS/EC2",
            MetricName="CPUUtilization",
            Dimensions=[
                {"Name": "InstanceId", "Value": instance_id}
            ],
            StartTime=start,
            EndTime=end,
            Period=300,
            Statistics=["Average", "Maximum"],
        )

        points = sorted(
            response.get("Datapoints", []),
            key=lambda point: point["Timestamp"],
        )

        return {
            "instance_id": instance_id,
            "unit": "Percent",
            "points": [
                {
                    "time": point["Timestamp"].isoformat(),
                    "average": round(point["Average"], 2),
                    "maximum": round(point["Maximum"], 2),
                }
                for point in points
            ],
        }

    except Exception as exc:
        raise translate_aws_error(exc)


class ActionRequest(BaseModel):
    action: Literal["start", "stop", "reboot", "terminate"]

    instance_id: str = Field(
        pattern=r"^i-[0-9a-fA-F]{8,17}$"
    )

    confirm_instance_id: str
    reason: str = Field(min_length=5, max_length=300)

def write_audit_log(
    actor: str,
    action: str,
    resource_id: str,
    status_value: str,
    details: dict,
) -> None:
    db = SessionLocal()
    try:
        record = ActionAuditLog(
            actor=actor,
            action=action,
            resource_id=resource_id,
            status=status_value,
            details=details,
        )
        db.add(record)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to persist FinOps audit log")
        raise
    finally:
        db.close()

@app.post("/api/actions")
def resource_action(
    payload: ActionRequest,
    user: str = Depends(authenticate),
    origin: str | None = Header(default=None),
    x_finops_csrf: str | None = Header(default=None),
):
    if not WRITE_ENABLED:
        try:
            write_audit_log(
                actor=user,
                action=payload.action,
                resource_id=payload.instance_id,
                status_value="rejected",
                details={
                    "reason": payload.reason,
                    "message": "Write actions are disabled by configuration",
                },
            )
        except Exception:
            logger.exception("Could not persist rejected action audit")

        raise HTTPException(
            403,
            "Write actions are disabled by configuration",
        )
    # This MVP accepts browser writes only from its own origin.
    # Use HTTPS, secure session-based CSRF protection, and an
    # approval workflow before exposing it to a team.
    if origin:
        expected = os.getenv("FINOPS_PUBLIC_ORIGIN", "")
        if not expected or origin.rstrip("/") != expected.rstrip("/"):
            raise HTTPException(403, "Untrusted request origin")

    # Prototype confirmation token only. This is not production-grade
    # CSRF protection; see the security checklist below.
    if x_finops_csrf != "confirm-finops-action":
        raise HTTPException(
            400, "Missing action confirmation header"
        )

    if not hmac.compare_digest(
        payload.instance_id, payload.confirm_instance_id
    ):
        raise HTTPException(
            400, "Confirmed instance ID does not match"
        )

    try:
        ec2 = aws_client("ec2")

        response = ec2.describe_instances(
            InstanceIds=[payload.instance_id]
        )

        instances = [
            instance
            for reservation in response.get("Reservations", [])
            for instance in reservation.get("Instances", [])
        ]

        if not instances:
            raise HTTPException(404, "Instance not found")

        instance = instances[0]
        tags = {
            tag["Key"]: tag["Value"]
            for tag in instance.get("Tags", [])
        }
        state = instance.get("State", {}).get(
            "Name", "unknown"
        )

        if tags.get("FinOpsManaged", "").lower() != "true":
            raise HTTPException(
                403,
                "Instance must have FinOpsManaged=true",
            )

        if payload.action == "start":
            if state != "stopped":
                raise HTTPException(
                    409, f"Start requires stopped state; got {state}"
                )
            result = ec2.start_instances(
                InstanceIds=[payload.instance_id]
            )

        elif payload.action == "stop":
            if state != "running":
                raise HTTPException(
                    409, f"Stop requires running state; got {state}"
                )
            result = ec2.stop_instances(
                InstanceIds=[payload.instance_id]
            )

        elif payload.action == "reboot":
            if state != "running":
                raise HTTPException(
                    409, f"Reboot requires running state; got {state}"
                )
            result = ec2.reboot_instances(
                InstanceIds=[payload.instance_id]
            )

        else:
            if state not in ("running", "stopped"):
                raise HTTPException(
                    409, f"Termination blocked for state {state}"
                )

            if tags.get("Environment", "").lower() == "production":
                raise HTTPException(
                    403,
                    "MVP blocks termination of production instances",
                )

            result = ec2.terminate_instances(
                InstanceIds=[payload.instance_id]
            )

        # Temporary MVP audit event. Container logs are not a
        # durable or tamper-resistant audit system.
        logger.info(
            "resource_action actor=%s action=%s instance=%s "
            "reason=%r prior_state=%s time=%s",
            user,
            payload.action,
            payload.instance_id,
            payload.reason,
            state,
            datetime.now(timezone.utc).isoformat(),
        )

        return {
            "accepted": True,
            "action": payload.action,
            "instance_id": payload.instance_id,
            "prior_state": state,
            "aws_http_status": result.get(
                "ResponseMetadata", {}
            ).get("HTTPStatusCode"),
        }

    except HTTPException:
        raise
    except Exception as exc:
        raise translate_aws_error(exc)

@app.get("/api/audit-logs")
def get_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: str = Depends(authenticate),
    db: Session = Depends(get_db),
):
    statement = (
        select(ActionAuditLog)
        .order_by(desc(ActionAuditLog.created_at))
        .limit(limit)
        .offset(offset)
    )

    records = db.execute(statement).scalars().all()

    return {
        "count": len(records),
        "limit": limit,
        "offset": offset,
        "data": [
            {
                "id": record.id,
                "actor": record.actor,
                "action": record.action,
                "resource_id": record.resource_id,
                "status": record.status,
                "details": record.details,
                "created_at": (
                    record.created_at.isoformat()
                    if record.created_at
                    else None
                ),
            }
            for record in records
        ],
    }
