"""Payment Service."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fastapi import Depends, HTTPException
from app.core.config import settings
from app.schemas.auth import AuthUser
from app.schemas.domain import PaymentCreate, PaymentReview, SlipSubmit
from app.services.auth_service import get_current_user
from app.services.data_api import get_one, insert_rows, patch_rows, select_rows
from app.services.common import _promptpay_payload, owned_order, require_role
from app.services.payment_qr import qr_images
from app.services.order_expiry_service import expire_overdue_orders

QR_TTL_MINUTES = 15
def _is_expired(value: str) -> bool:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) <= datetime.now(timezone.utc)


def _demo_id() -> str:
    return (getattr(settings, "demo_promptpay_id", None) or "").strip()


def _is_demo(shop: dict | None) -> bool:
    return not str((shop or {}).get("promptpay_id") or "").strip() and bool(_demo_id())


def resolve_payee(shop: dict | None) -> tuple[str, bool]:
    """PromptPay ID ที่ลูกค้าต้องโอนให้ คืน (id, เป็นเบอร์ทดสอบหรือไม่)

    ใช้ของร้านก่อน ถ้าร้านยังไม่ตั้งไว้จะใช้เบอร์ทดสอบจาก env DEMO_PROMPTPAY_ID (สำหรับ demo เท่านั้น
    ตอนใช้งานจริงให้ลบตัวแปรนี้ออก ไม่งั้นร้านที่ลืมตั้งค่าจะรับเงินเข้าบัญชีทดสอบ)
    """
    own = str((shop or {}).get("promptpay_id") or "").strip()
    if own:
        return own, False
    if _demo_id():
        return _demo_id(), True
    raise HTTPException(422, "Shop has not configured a PromptPay ID.")


def validate_payee(shop: dict | None) -> None:
    """เรียกก่อนสร้างออเดอร์ เพื่อไม่ให้เกิดออเดอร์ที่จ่ายเงินไม่ได้ (422 ถ้าไม่มี/รูปแบบ ID ไม่ถูก)"""
    payee, _ = resolve_payee(shop)
    _promptpay_payload(payee, Decimal("1.00"))


def qr_info(row: dict, *, is_demo: bool, amount: str, expires_at: str) -> dict:
    """ข้อมูลที่ front ใช้แสดง QR มีทั้ง payload, รูป PNG (data URI) และ SVG"""
    return {
        "payment_id": row["payment_id"], "status": row["status"], "amount": amount, "expires_at": expires_at,
        "payee_is_demo": is_demo, "qr_payload": row["qr_payload"], **qr_images(row["qr_payload"]),
    }


async def issue_payment(order: dict, shop: dict) -> tuple[dict, dict]:
    """สร้างแถว payments พร้อม QR ให้ออเดอร์ที่ยังไม่มี payment (ไม่เช็คสิทธิ์ ผู้เรียกต้องเช็คเอง)"""
    payee, is_demo = resolve_payee(shop)
    amount = Decimal(str(order["total_amount"]))
    qr_payload = _promptpay_payload(payee, amount)
    expires = datetime.now(timezone.utc) + timedelta(minutes=QR_TTL_MINUTES)
    rows = await insert_rows("payments", {
        "order_id": order["order_id"], "amount": str(amount), "qr_payload": qr_payload,
        "qr_expires_at": expires.isoformat(), "status": "waiting_slip",
    })
    if not rows:
        raise HTTPException(502, "Could not create payment.")
    return rows[0], qr_info(rows[0], is_demo=is_demo, amount=str(amount), expires_at=expires.isoformat())


async def create_payment(payload: PaymentCreate, user: AuthUser = Depends(get_current_user)):
    order = await owned_order(payload.order_id, user)
    if order.get("status") == "pending_payment" and await expire_overdue_orders(order_id=order["order_id"]):
        raise HTTPException(409, "This order was cancelled because the payment window has passed.")
    if order.get("status") != "pending_payment":
        raise HTTPException(409, "This order is not awaiting payment.")
    existing = await get_one("payments", {"order_id": f"eq.{payload.order_id}"})
    shop = await get_one("shops", {"shop_id": f"eq.{order['shop_id']}"})
    if existing:
        if existing.get("status") == "waiting_slip" and not _is_expired(existing["qr_expires_at"]):
            info = qr_info(existing, is_demo=_is_demo(shop), amount=str(existing["amount"]),
                           expires_at=existing["qr_expires_at"])
            return {"payment": existing, "qr_payload": info["qr_payload"], "amount": info["amount"],
                    "expires_at": info["expires_at"], "payee_is_demo": info["payee_is_demo"],
                    "qr_image_png": info["qr_image_png"], "qr_svg": info["qr_svg"]}
        raise HTTPException(409, "A payment record already exists for this order.")
    if not shop:
        raise HTTPException(422, "Shop has not configured a PromptPay ID.")
    row, info = await issue_payment(order, shop)
    return {"payment": row, "qr_payload": info["qr_payload"], "amount": info["amount"],
            "expires_at": info["expires_at"], "payee_is_demo": info["payee_is_demo"],
            "qr_image_png": info["qr_image_png"], "qr_svg": info["qr_svg"],
            "note": "QR creation does not confirm payment. Wait for transaction verification or admin review."}


async def get_order_payment_qr(order_id: int, user: AuthUser = Depends(get_current_user)):
    """ดึง QR เดิมของออเดอร์ซ้ำ (เช่น ลูกค้ารีเฟรชหน้า) ใช้ได้ก่อน QR หมดอายุเท่านั้น"""
    order = await owned_order(order_id, user)
    if order.get("status") != "pending_payment":
        raise HTTPException(409, "This order is not awaiting payment.")
    payment = await get_one("payments", {"order_id": f"eq.{order_id}"})
    if not payment:
        raise HTTPException(404, "No payment has been created for this order.")
    if payment.get("status") != "waiting_slip":
        raise HTTPException(409, "This payment is no longer waiting for a slip.")
    if _is_expired(payment["qr_expires_at"]):
        await expire_overdue_orders(order_id=order_id)  # QR หมดอายุ ยกเลิกออเดอร์ให้เลย
        raise HTTPException(410, "Payment QR has expired.")
    shop = await get_one("shops", {"shop_id": f"eq.{order['shop_id']}"})
    return qr_info(payment, is_demo=_is_demo(shop), amount=str(payment["amount"]), expires_at=payment["qr_expires_at"])


async def submit_payment_slip(payment_id: int, payload: SlipSubmit, user: AuthUser = Depends(get_current_user)):
    payment = await get_one("payments", {"payment_id": f"eq.{payment_id}"})
    if not payment:
        raise HTTPException(404, "Payment not found.")
    order = await owned_order(payment["order_id"], user)
    if order.get("status") != "pending_payment":
        raise HTTPException(409, "This order is no longer awaiting payment.")
    if payment.get("status") != "waiting_slip":
        raise HTTPException(409, "This payment is no longer waiting for a slip.")
    if datetime.fromisoformat(payment["qr_expires_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc):
        await patch_rows("payments", {"payment_id": f"eq.{payment_id}"}, {"status": "expired"})
        await expire_overdue_orders(order_id=payment["order_id"])  # ยกเลิกออเดอร์ที่หมดเวลา
        raise HTTPException(410, "Payment QR has expired.")
    rows = await patch_rows("payments", {"payment_id": f"eq.{payment_id}", "status": "eq.waiting_slip"},
                            {"slip_image_url": payload.slip_image_url, "status": "manual_check"})
    if not rows:
        raise HTTPException(409, "Payment status changed; refresh and try again.")
    return rows[0]


async def my_payments(user: AuthUser = Depends(get_current_user)):
    await expire_overdue_orders(user_id=user.user_id)
    orders = await select_rows("orders", filters={"user_id": f"eq.{user.user_id}"}, limit=100)
    ids = [str(o["order_id"]) for o in orders]
    if not ids:
        return []
    return await select_rows("payments", filters={"order_id": f"in.({','.join(ids)})"}, order="payment_id.desc", limit=100)


async def admin_payments(verify_status: str | None = None, user: AuthUser = Depends(get_current_user)):
    require_role(user, "admin")
    await expire_overdue_orders()
    filters = {"status": f"eq.{verify_status}"} if verify_status else None
    return await select_rows("payments", filters=filters, order="payment_id.desc", limit=100)


async def admin_review_payment(payment_id: int, payload: PaymentReview, user: AuthUser = Depends(get_current_user)):
    require_role(user, "admin")
    if payload.verify_status not in {"passed", "failed"}:
        raise HTTPException(422, "verify_status must be passed or failed.")
    payment = await get_one("payments", {"payment_id": f"eq.{payment_id}"})
    if not payment:
        raise HTTPException(404, "Payment not found.")
    if payment.get("status") not in {"manual_check", "waiting_slip"}:
        raise HTTPException(409, "Payment has already been reviewed or is expired.")
    target_status = "manual_passed" if payload.verify_status == "passed" else "manual_failed"
    rows = await patch_rows("payments", {"payment_id": f"eq.{payment_id}", "status": f"in.(manual_check,waiting_slip)"},
                            {"status": target_status, "verified_at": datetime.now(timezone.utc).isoformat(), "reviewed_by": user.user_id})
    if not rows:
        raise HTTPException(409, "Payment was reviewed concurrently.")
    if payload.verify_status == "passed":
        now = datetime.now(timezone.utc).isoformat()
        await patch_rows("orders", {"order_id": f"eq.{payment['order_id']}", "status": "eq.pending_payment"},
                         {"status": "paid", "paid_at": now, "updated_at": now})
        await insert_rows("order_status_logs", {"order_id": payment["order_id"], "from_status": "pending_payment",
                          "to_status": "paid", "actor_type": "system", "actor_user_id": user.user_id})
    return rows[0]

