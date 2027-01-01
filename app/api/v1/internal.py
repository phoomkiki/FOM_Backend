import hmac

from fastapi import APIRouter, Header, HTTPException
from app.core.config import settings
from app.services import order_expiry_service

router = APIRouter()


@router.post('/internal/expire-orders', tags=['Internal'], include_in_schema=False)
async def expire_orders(authorization: str | None = Header(None)):
    """เรียกโดย Vercel Schedules ทุก 15 นาที (ส่ง Authorization: Bearer <CRON_SECRET> มาให้เอง)
    เส้นทางนี้เป็น URL สาธารณะ จึงต้องมี secret ถ้าไม่ได้ตั้ง CRON_SECRET จะปฏิเสธทุกคำขอ"""
    secret = (getattr(settings, "cron_secret", None) or "").strip()
    if not secret:
        raise HTTPException(503, "CRON_SECRET is not configured.")
    expected = f"Bearer {secret}".encode()
    if not authorization or not hmac.compare_digest(authorization.encode(), expected):
        raise HTTPException(401, "Invalid or missing cron credentials.")
    cancelled = await order_expiry_service.expire_overdue_orders(strict=True)
    return {"cancelled": len(cancelled), "order_ids": cancelled}
