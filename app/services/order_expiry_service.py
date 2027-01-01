"""ยกเลิกออเดอร์อัตโนมัติเมื่อ QR ชำระเงินหมดอายุ

ฟังก์ชัน expire_overdue_orders ตัวเดียวถูกเรียกจาก 2 ทาง
  1) ตอนมีคนเปิดดู (lazy): รายการออเดอร์ของลูกค้า/ร้าน/แอดมิน และการดู/ขอ/ส่งสลิปของ QR
     ทำให้คนที่เปิดดูเห็นสถานะที่ถูกต้องทันที
  2) งานตั้งเวลา: POST /api/v1/internal/expire-orders (Vercel Schedules ทุก 15 นาที)
     กวาดออเดอร์ที่ไม่มีใครเปิดดู

กติกา
  - ออเดอร์ pending_payment ที่ payment เป็น waiting_slip และ qr_expires_at เลยเวลาแล้ว
    (หรือ payment เป็น expired อยู่แล้ว) -> payment = expired, order = cancelled (cancelled_by = system)
  - ออเดอร์ pending_payment ที่ไม่มีแถว payment เลย (สร้าง QR พัง/เป็นออเดอร์เก่า) ยกเลิกเมื่อผ่านไป
    NO_PAYMENT_GRACE_MINUTES นาทีนับจากสร้างออเดอร์
  - ไม่แตะออเดอร์ที่ลูกค้าส่งสลิปแล้ว (manual_check รอแอดมินตรวจ) หรือออเดอร์สถานะอื่น
  - ทุกการอัปเดตมีเงื่อนไขสถานะเดิม จึงปลอดภัยเมื่อชนกับการส่งสลิป/แอดมินอนุมัติพอดี รันซ้ำได้
    และถ้ารอบก่อนทำค้างครึ่งทาง (payment เป็น expired แต่ออเดอร์ยังไม่ถูกยกเลิก) รอบหน้าซ่อมให้เอง
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from app.services.data_api import insert_rows, patch_rows, select_rows

logger = logging.getLogger(__name__)

QR_EXPIRED_REASON = "Payment QR expired"
NO_PAYMENT_REASON = "Payment was not started in time"
NO_PAYMENT_GRACE_MINUTES = 30
# ออเดอร์ที่อายุน้อยกว่านี้ยังไม่มีทางหมดอายุ (QR มีอายุ QR_TTL_MINUTES นับจากตอนออก ซึ่งไม่เร็วกว่าตอนสร้างออเดอร์)
# ค่านี้ต้องไม่มากกว่า payment_service.QR_TTL_MINUTES (มีเทสต์ตรวจ)
MIN_AGE_MINUTES = 15
MAX_PER_RUN = 50       # จำนวนออเดอร์สูงสุดที่ยกเลิกต่อครั้ง กันงานยาวเกินเวลาของ function ที่เหลือรอบหน้า
PAGE = 100
MAX_SCAN = 1000


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def _pending_orders(cutoff: datetime, *, user_id, shop_id, order_id) -> list[dict]:
    filters = {"status": "eq.pending_payment", "created_at": f"lt.{_iso_z(cutoff)}"}
    if user_id is not None:
        filters["user_id"] = f"eq.{user_id}"
    if shop_id is not None:
        filters["shop_id"] = f"eq.{shop_id}"
    if order_id is not None:
        filters["order_id"] = f"eq.{order_id}"
    rows: list[dict] = []
    offset = 0
    while offset < MAX_SCAN:
        batch = await select_rows(
            "orders", select="order_id,created_at", filters=filters, order="order_id.asc", limit=PAGE, offset=offset
        )
        rows.extend(batch)
        if len(batch) < PAGE:
            break
        offset += PAGE
    return rows


async def _payments_of(order_ids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for start in range(0, len(order_ids), PAGE):
        chunk = order_ids[start:start + PAGE]
        rows = await select_rows(
            "payments",
            select="payment_id,order_id,status,qr_expires_at",
            filters={"order_id": f"in.({','.join(map(str, chunk))})"},
            limit=PAGE,
        )
        out.update({r["order_id"]: r for r in rows})
    return out


def _overdue_reason(order: dict, payment: dict | None, now: datetime) -> str | None:
    if payment is None:
        created = _parse(order.get("created_at"))
        if created and created + timedelta(minutes=NO_PAYMENT_GRACE_MINUTES) <= now:
            return NO_PAYMENT_REASON
        return None
    status = payment.get("status")
    if status == "expired":
        return QR_EXPIRED_REASON
    if status == "waiting_slip":
        expires = _parse(payment.get("qr_expires_at"))
        if expires and expires <= now:
            return QR_EXPIRED_REASON
    return None  # manual_check / manual_passed / manual_failed ฯลฯ ไม่เกี่ยวกับการหมดอายุ


async def _cancel(order: dict, payment: dict | None, reason: str, now: datetime) -> bool:
    """คืน True ถ้ายกเลิกออเดอร์ได้ในครั้งนี้ False ถ้าสถานะเปลี่ยนไปก่อน (เช่น เพิ่งส่งสลิป)"""
    if payment is not None and payment.get("status") == "waiting_slip":
        rows = await patch_rows(
            "payments",
            {"payment_id": f"eq.{payment['payment_id']}", "status": "eq.waiting_slip"},
            {"status": "expired"},
        )
        if not rows:
            return False
    stamp = now.isoformat()
    rows = await patch_rows(
        "orders",
        {"order_id": f"eq.{order['order_id']}", "status": "eq.pending_payment"},
        {"status": "cancelled", "cancelled_by": "system", "cancel_reason": reason,
         "cancelled_at": stamp, "updated_at": stamp},
    )
    if not rows:
        return False
    try:
        await insert_rows("order_status_logs", {
            "order_id": order["order_id"], "from_status": "pending_payment", "to_status": "cancelled",
            "actor_type": "system", "actor_user_id": None, "reason": reason,
        })
    except HTTPException as exc:  # บันทึกประวัติไม่สำเร็จ ไม่ย้อนการยกเลิก
        logger.warning("order_expiry: บันทึก order_status_logs ของออเดอร์ %s ไม่สำเร็จ (%s)", order["order_id"], exc.detail)
    return True


async def expire_overdue_orders(*, user_id: int | None = None, shop_id: int | None = None,
                                order_id: int | None = None, limit: int = MAX_PER_RUN,
                                strict: bool = False, now: datetime | None = None) -> list[int]:
    """ยกเลิกออเดอร์ที่ QR หมดอายุ คืนรายการ order_id ที่ถูกยกเลิกในครั้งนี้

    ไม่ระบุตัวกรอง = กวาดทั้งระบบ (ใช้โดยงานตั้งเวลา/แอดมิน) ระบุ user_id / shop_id / order_id = เฉพาะขอบเขตนั้น
    strict=False (ค่าเริ่มต้น): ถ้าฐานข้อมูลมีปัญหาจะบันทึกเตือนแล้วคืน [] ไม่ทำให้คำขอของผู้ใช้ล้ม
    strict=True: ปล่อย HTTPException ของขั้นดึงรายการออกไป (ใช้ใน endpoint ตั้งเวลา เพื่อให้เห็นใน log ของ Vercel)
    """
    now = now or datetime.now(timezone.utc)
    try:
        orders = await _pending_orders(
            now - timedelta(minutes=MIN_AGE_MINUTES), user_id=user_id, shop_id=shop_id, order_id=order_id
        )
        payments = await _payments_of([o["order_id"] for o in orders]) if orders else {}
    except HTTPException as exc:
        if strict:
            raise
        logger.warning("order_expiry: ดึงรายการออเดอร์ไม่สำเร็จ (%s)", exc.detail)
        return []

    cancelled: list[int] = []
    for order in orders:
        if len(cancelled) >= limit:
            break
        payment = payments.get(order["order_id"])
        reason = _overdue_reason(order, payment, now)
        if reason is None:
            continue
        try:
            if await _cancel(order, payment, reason, now):
                cancelled.append(order["order_id"])
        except HTTPException as exc:  # ออเดอร์นี้พลาด รอบหน้าลองใหม่ ไม่กระทบออเดอร์อื่น
            logger.warning("order_expiry: ยกเลิกออเดอร์ %s ไม่สำเร็จ (%s)", order["order_id"], exc.detail)
    if cancelled:
        logger.info("order_expiry: ยกเลิกออเดอร์ที่หมดเวลาชำระเงิน %d รายการ: %s", len(cancelled), cancelled)
    return cancelled
