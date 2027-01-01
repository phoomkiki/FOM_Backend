"""ทดสอบการสร้าง QR PromptPay ตอนสร้างออเดอร์/ชำระเงิน (ใช้ฐานข้อมูลจำลอง ไม่ยิง Supabase จริง)"""
import asyncio
import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.services import payment_qr
from app.services import payment_service as ps

PAYLOAD = "00020101021229370016A0000006770101110113006681234567853037645406123.455802TH6304B5E2"
USER = SimpleNamespace(user_id=10, role="customer")


def iso(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def order(**kw):
    return {"order_id": 7, "status": "pending_payment", "shop_id": 1, "total_amount": "123.45", **kw}


class Fake:
    """แทนที่ฟังก์ชันเข้าถึงข้อมูลของ payment_service"""

    def __init__(self, monkeypatch, *, order_row=None, payment=None, shop=None):
        self.inserted = []
        self.tables = {"payments": payment, "shops": shop if shop is not None else {"shop_id": 1, "promptpay_id": "0812345678"}}

        async def owned_order(order_id, user):
            return order_row or order()

        async def get_one(table, filters, select="*"):
            return self.tables.get(table)

        async def insert_rows(table, row):
            self.inserted.append((table, row))
            return [{**row, "payment_id": 99}]

        self.expire_calls, self.expire_result, self.patched = [], [], []

        async def expire(**kw):
            self.expire_calls.append(kw)
            return self.expire_result

        async def patch_rows(table, filters, body):
            self.patched.append((table, filters, body))
            return [{"payment_id": 5, **body}]

        async def select_rows(table, **kw):
            return self.tables.get(f"select:{table}", [])

        monkeypatch.setattr(ps, "owned_order", owned_order)
        monkeypatch.setattr(ps, "get_one", get_one)
        monkeypatch.setattr(ps, "insert_rows", insert_rows)
        monkeypatch.setattr(ps, "expire_overdue_orders", expire)
        monkeypatch.setattr(ps, "patch_rows", patch_rows)
        monkeypatch.setattr(ps, "select_rows", select_rows)
        monkeypatch.setattr(ps.settings, "demo_promptpay_id", None, raising=False)


def existing_payment(**kw):
    return {"payment_id": 5, "order_id": 7, "amount": "123.45", "qr_payload": PAYLOAD, "status": "waiting_slip",
            "qr_expires_at": iso(10), **kw}


# ---------- ตัววาดรูป ----------
def test_png_is_a_real_png_data_uri():
    uri = payment_qr.png_data_uri(PAYLOAD)
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1])[:8] == b"\x89PNG\r\n\x1a\n"


def test_svg_scales_with_container_and_has_white_background():
    svg = payment_qr.svg_string(PAYLOAD)
    assert svg.startswith("<svg") and "viewBox=" in svg
    assert "mm" not in svg.split(">", 1)[0]          # ไม่ล็อกขนาดเป็นมิลลิเมตร
    assert 'fill="#ffffff"' in svg                    # พื้นหลังขาวเสมอ (กันธีมมืด)


def test_empty_payload_is_rejected():
    with pytest.raises(ValueError):
        payment_qr.qr_images("")


# ---------- เลือกบัญชีรับเงิน ----------
def test_shop_promptpay_id_wins_over_demo(monkeypatch):
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", "0899999999", raising=False)
    assert ps.resolve_payee({"promptpay_id": " 0812345678 "}) == ("0812345678", False)


def test_demo_id_is_used_and_flagged_when_shop_has_none(monkeypatch):
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", "0899999999", raising=False)
    assert ps.resolve_payee({"promptpay_id": None}) == ("0899999999", True)
    assert ps.resolve_payee({}) == ("0899999999", True)


def test_no_shop_id_and_no_demo_id_is_422(monkeypatch):
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", None, raising=False)
    with pytest.raises(HTTPException) as exc:
        ps.resolve_payee({"promptpay_id": ""})
    assert exc.value.status_code == 422


def test_validate_payee_rejects_malformed_id_before_an_order_exists(monkeypatch):
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", None, raising=False)
    ps.validate_payee({"promptpay_id": "0812345678"})        # ผ่าน
    ps.validate_payee({"promptpay_id": "1234567890123"})     # เลขบัตร/นิติบุคคล 13 หลักผ่าน
    with pytest.raises(HTTPException) as exc:
        ps.validate_payee({"promptpay_id": "12345"})
    assert exc.value.status_code == 422


# ---------- POST /payments ----------
def test_create_payment_returns_qr_in_all_formats(monkeypatch):
    fake = Fake(monkeypatch)
    out = asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert out["amount"] == "123.45" and out["payee_is_demo"] is False
    assert out["qr_payload"] == PAYLOAD
    assert out["qr_image_png"].startswith("data:image/png;base64,") and out["qr_svg"].startswith("<svg")
    assert out["payment"]["payment_id"] == 99 and "note" in out
    (table, row), = fake.inserted
    assert table == "payments" and row["order_id"] == 7 and row["status"] == "waiting_slip"
    expires = datetime.fromisoformat(row["qr_expires_at"])
    assert timedelta(minutes=14) < expires - datetime.now(timezone.utc) < timedelta(minutes=16)


def test_amount_comes_from_the_order_not_the_client(monkeypatch):
    fake = Fake(monkeypatch, order_row=order(total_amount="250.00"))
    out = asyncio.run(ps.create_payment(SimpleNamespace(order_id=7, amount=1), USER))
    assert out["amount"] == "250.00" and "5406250.00" in out["qr_payload"]


def test_create_payment_uses_demo_number_when_shop_has_none(monkeypatch):
    Fake(monkeypatch, shop={"shop_id": 1, "promptpay_id": None})
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", "0899999999", raising=False)
    out = asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert out["payee_is_demo"] is True and "0066899999999" in out["qr_payload"]


def test_unexpired_payment_is_reused_without_inserting(monkeypatch):
    fake = Fake(monkeypatch, payment=existing_payment())
    out = asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert fake.inserted == [] and out["qr_payload"] == PAYLOAD and out["qr_image_png"].startswith("data:image/png")


def test_expired_payment_cannot_be_recreated(monkeypatch):
    Fake(monkeypatch, payment=existing_payment(qr_expires_at=iso(-1)))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert exc.value.status_code == 409


def test_order_must_be_waiting_for_payment(monkeypatch):
    Fake(monkeypatch, order_row=order(status="paid"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert exc.value.status_code == 409


# ---------- GET /orders/{id}/payment-qr ----------
def fetch_qr():
    return asyncio.run(ps.get_order_payment_qr(7, USER))


def test_refetch_returns_same_qr(monkeypatch):
    Fake(monkeypatch, payment=existing_payment())
    out = fetch_qr()
    assert out["qr_payload"] == PAYLOAD and out["payment_id"] == 5 and out["status"] == "waiting_slip"
    assert out["qr_image_png"].startswith("data:image/png") and out["qr_svg"].startswith("<svg")


@pytest.mark.parametrize("payment, code", [
    (None, 404),                                               # ยังไม่เคยสร้าง QR
    (existing_payment(status="manual_check"), 409),            # ส่งสลิปแล้ว ไม่ต้องใช้ QR
    (existing_payment(qr_expires_at=iso(-1)), 410),            # หมดอายุ
])
def test_refetch_error_cases(monkeypatch, payment, code):
    Fake(monkeypatch, payment=payment)
    with pytest.raises(HTTPException) as exc:
        fetch_qr()
    assert exc.value.status_code == code


# ---------- ยกเลิกออเดอร์อัตโนมัติเมื่อ QR หมดอายุ ----------
def test_create_payment_for_an_overdue_order_reports_cancellation(monkeypatch):
    fake = Fake(monkeypatch, payment=existing_payment(qr_expires_at=iso(-1)))
    fake.expire_result = [7]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert exc.value.status_code == 409 and "cancelled" in exc.value.detail
    assert fake.expire_calls == [{"order_id": 7}] and fake.inserted == []


def test_create_payment_skips_the_expiry_check_for_orders_not_pending(monkeypatch):
    fake = Fake(monkeypatch, order_row=order(status="cancelled"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(ps.create_payment(SimpleNamespace(order_id=7), USER))
    assert exc.value.status_code == 409 and fake.expire_calls == []


def test_refetch_for_a_cancelled_order_is_409(monkeypatch):
    Fake(monkeypatch, order_row=order(status="cancelled"), payment=existing_payment(status="expired"))
    with pytest.raises(HTTPException) as exc:
        fetch_qr()
    assert exc.value.status_code == 409


def test_refetch_after_expiry_cancels_the_order(monkeypatch):
    fake = Fake(monkeypatch, payment=existing_payment(qr_expires_at=iso(-1)))
    with pytest.raises(HTTPException) as exc:
        fetch_qr()
    assert exc.value.status_code == 410 and fake.expire_calls == [{"order_id": 7}]


def submit(payment_id=5):
    return asyncio.run(ps.submit_payment_slip(payment_id, SimpleNamespace(slip_image_url="https://x/slip.jpg"), USER))


def test_slip_is_accepted_before_expiry(monkeypatch):
    fake = Fake(monkeypatch, payment=existing_payment())
    out = submit()
    assert out["status"] == "manual_check" and fake.expire_calls == []
    assert fake.patched[0][2] == {"slip_image_url": "https://x/slip.jpg", "status": "manual_check"}


def test_late_slip_expires_the_payment_and_cancels_the_order(monkeypatch):
    fake = Fake(monkeypatch, payment=existing_payment(qr_expires_at=iso(-1)))
    with pytest.raises(HTTPException) as exc:
        submit()
    assert exc.value.status_code == 410
    assert fake.patched[0][2] == {"status": "expired"} and fake.expire_calls == [{"order_id": 7}]


def test_slip_for_a_cancelled_order_is_refused(monkeypatch):
    fake = Fake(monkeypatch, order_row=order(status="cancelled"), payment=existing_payment())
    with pytest.raises(HTTPException) as exc:
        submit()
    assert exc.value.status_code == 409 and fake.patched == []


def test_payment_lists_expire_overdue_orders_first(monkeypatch):
    fake = Fake(monkeypatch)
    fake.tables["select:orders"] = [{"order_id": 7}]
    asyncio.run(ps.my_payments(USER))
    assert fake.expire_calls == [{"user_id": 10}]
    asyncio.run(ps.admin_payments(None, SimpleNamespace(user_id=1, role="admin")))
    assert fake.expire_calls[-1] == {}


def test_payment_ttl_matches_the_documented_fifteen_minutes():
    assert ps.QR_TTL_MINUTES == 15


# ---------- เส้นทางจริงของแอป ----------
def test_payment_qr_endpoint_requires_authentication():
    from app.main import app
    assert TestClient(app).get("/api/v1/orders/1/payment-qr").status_code == 401


def test_openapi_lists_payment_qr_endpoint():
    from app.main import app
    assert "get" in app.openapi()["paths"]["/api/v1/orders/{order_id}/payment-qr"]
