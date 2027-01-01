"""ทดสอบการยกเลิกออเดอร์อัตโนมัติเมื่อ QR ชำระเงินหมดอายุ (ใช้ฐานข้อมูลจำลอง)"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fake_db import FakeDB, wire
from app.services import order_expiry_service as ex
from app.services import payment_service as ps

NOW = datetime.now(timezone.utc)


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat()


def order(oid, age, *, status="pending_payment", user_id=10, shop_id=1):
    return {"order_id": oid, "user_id": user_id, "shop_id": shop_id, "status": status,
            "created_at": ago(age), "cancelled_by": None, "cancel_reason": None, "cancelled_at": None}


def payment(oid, *, expires_in, status="waiting_slip"):
    return {"payment_id": 100 + oid, "order_id": oid, "status": status,
            "qr_expires_at": (NOW + timedelta(minutes=expires_in)).isoformat()}


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB({"orders": [], "payments": [], "order_status_logs": []})
    wire(monkeypatch, fake, ex)
    return fake


def run(**kw):
    return asyncio.run(ex.expire_overdue_orders(now=NOW, **kw))


def get(db, oid):
    return next(r for r in db.t["orders"] if r["order_id"] == oid)


def pay(db, oid):
    return next(r for r in db.t["payments"] if r["order_id"] == oid)


# ---------- กติกาหลัก ----------
def test_overdue_waiting_slip_is_expired_and_order_cancelled(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-5)]
    assert run() == [1]
    o = get(db, 1)
    assert o["status"] == "cancelled" and o["cancelled_by"] == "system"
    assert o["cancel_reason"] == ex.QR_EXPIRED_REASON and o["cancelled_at"] and o["updated_at"]
    assert pay(db, 1)["status"] == "expired"
    (log,) = db.t["order_status_logs"]
    assert (log["order_id"], log["from_status"], log["to_status"], log["actor_type"]) == (1, "pending_payment", "cancelled", "system")
    assert log["reason"] == ex.QR_EXPIRED_REASON and log["actor_user_id"] is None


def test_not_yet_expired_is_untouched(db):
    db.t["orders"] = [order(1, 10)]
    db.t["payments"] = [payment(1, expires_in=5)]
    assert run() == []
    assert get(db, 1)["status"] == "pending_payment" and pay(db, 1)["status"] == "waiting_slip"


@pytest.mark.parametrize("status", ["manual_check", "manual_passed", "manual_failed"])
def test_orders_with_a_submitted_slip_are_never_auto_cancelled(db, status):
    db.t["orders"] = [order(1, 60)]
    db.t["payments"] = [payment(1, expires_in=-30, status=status)]
    assert run() == []
    assert get(db, 1)["status"] == "pending_payment"


def test_half_finished_run_is_repaired(db):
    """รอบก่อน payment ถูกเปลี่ยนเป็น expired แล้วแต่ออเดอร์ยังไม่ถูกยกเลิก รอบนี้ต้องซ่อม"""
    db.t["orders"] = [order(1, 40)]
    db.t["payments"] = [payment(1, expires_in=-20, status="expired")]
    assert run() == [1]
    assert get(db, 1)["status"] == "cancelled"


def test_order_without_payment_waits_for_grace_period(db):
    db.t["orders"] = [order(1, 20), order(2, ex.NO_PAYMENT_GRACE_MINUTES + 1)]
    assert run() == [2]
    assert get(db, 1)["status"] == "pending_payment"
    assert get(db, 2)["cancel_reason"] == ex.NO_PAYMENT_REASON
    assert db.t["payments"] == []


def test_other_statuses_are_ignored(db):
    db.t["orders"] = [order(1, 90, status="paid"), order(2, 90, status="cancelled"), order(3, 90, status="completed")]
    db.t["payments"] = [payment(1, expires_in=-60), payment(2, expires_in=-60), payment(3, expires_in=-60)]
    assert run() == []
    assert [o["status"] for o in db.t["orders"]] == ["paid", "cancelled", "completed"]


def test_running_twice_is_idempotent(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-5)]
    assert run() == [1]
    assert run() == []
    assert len(db.t["order_status_logs"]) == 1


# ---------- ชนกับคำขออื่น ----------
def test_slip_submitted_at_the_last_moment_wins(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-1)]

    def slip_arrives_first(table, filters, body):
        if table == "payments":
            pay(db, 1)["status"] = "manual_check"

    db.on_patch = slip_arrives_first
    assert run() == []
    assert get(db, 1)["status"] == "pending_payment" and db.t["order_status_logs"] == []


def test_order_changed_concurrently_is_not_cancelled(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-5)]

    def admin_marks_paid(table, filters, body):
        if table == "orders":
            get(db, 1)["status"] = "paid"

    db.on_patch = admin_marks_paid
    assert run() == []
    assert get(db, 1)["status"] == "paid" and db.t["order_status_logs"] == []


def test_failing_to_write_the_log_does_not_undo_the_cancellation(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-5)]
    db.fail("insert", "order_status_logs")
    assert run() == [1] and get(db, 1)["status"] == "cancelled"


# ---------- ขอบเขตและเพดาน ----------
def test_scope_by_user_shop_and_order(db):
    db.t["orders"] = [order(1, 20, user_id=10, shop_id=1), order(2, 20, user_id=11, shop_id=1), order(3, 20, user_id=10, shop_id=2)]
    db.t["payments"] = [payment(i, expires_in=-5) for i in (1, 2, 3)]
    assert run(user_id=11) == [2]
    assert run(shop_id=2) == [3]
    assert run(order_id=1) == [1]
    assert [o["status"] for o in db.t["orders"]] == ["cancelled"] * 3


def test_per_run_limit_leaves_the_rest_for_next_time(db):
    for i in range(1, 61):
        db.t["orders"].append(order(i, 20))
        db.t["payments"].append(payment(i, expires_in=-5))
    assert len(run()) == ex.MAX_PER_RUN == 50
    assert len(run()) == 10
    assert run() == []


def test_young_orders_are_not_even_scanned(db):
    db.t["orders"] = [order(1, ex.MIN_AGE_MINUTES - 5)]
    db.t["payments"] = [payment(1, expires_in=-1)]
    assert run() == []


def test_database_errors_do_not_break_the_caller_unless_strict(db):
    db.t["orders"] = [order(1, 20)]
    db.t["payments"] = [payment(1, expires_in=-5)]
    db.fail("select", "orders")
    assert run() == []
    with pytest.raises(HTTPException):
        run(strict=True)


def test_one_failing_order_does_not_stop_the_others(db):
    db.t["orders"] = [order(1, 20), order(2, 20)]
    db.t["payments"] = [payment(1, expires_in=-5), payment(2, expires_in=-5)]

    def first_fails(table, filters, body):
        if table == "payments" and filters["payment_id"] == "eq.101":
            raise HTTPException(502, "boom")

    db.on_patch = first_fails
    assert run() == [2]
    assert get(db, 1)["status"] == "pending_payment"


def test_time_constants_are_consistent_with_qr_lifetime():
    assert ex.MIN_AGE_MINUTES <= ps.QR_TTL_MINUTES          # ไม่ข้ามออเดอร์ที่หมดอายุจริง
    assert ex.NO_PAYMENT_GRACE_MINUTES >= ps.QR_TTL_MINUTES  # ออเดอร์ที่ไม่มี QR ยังมีเวลาขอ QR


# ---------- endpoint สำหรับตัวตั้งเวลา ----------
def cron_client(monkeypatch, secret="s3cret-s3cret-s3cret"):
    from app.api.v1.internal import router
    monkeypatch.setattr(ps.settings, "cron_secret", secret, raising=False)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    return TestClient(app), app


def test_cron_endpoint_requires_the_secret(monkeypatch):
    calls = []

    async def fake(**kw):
        calls.append(kw)
        return [4, 5]

    monkeypatch.setattr(ex, "expire_overdue_orders", fake)
    client, _ = cron_client(monkeypatch)
    url = "/api/v1/internal/expire-orders"
    assert client.post(url).status_code == 401
    assert client.post(url, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post(url, headers={"Authorization": "s3cret-s3cret-s3cret"}).status_code == 401
    assert calls == []
    ok = client.post(url, headers={"Authorization": "Bearer s3cret-s3cret-s3cret"})
    assert ok.status_code == 200 and calls == [{"strict": True}]


def test_cron_endpoint_is_closed_when_secret_is_not_configured(monkeypatch):
    client, _ = cron_client(monkeypatch, secret=None)
    r = client.post("/api/v1/internal/expire-orders", headers={"Authorization": "Bearer "})
    assert r.status_code == 503


def test_cron_endpoint_is_hidden_from_openapi(monkeypatch):
    _, app = cron_client(monkeypatch)
    assert "/api/v1/internal/expire-orders" not in app.openapi()["paths"]


def test_cron_endpoint_is_registered_in_the_real_app():
    from app.main import app
    status = TestClient(app).post("/api/v1/internal/expire-orders").status_code
    assert status in (401, 503)  # 404/405 = ยังไม่ได้ลงทะเบียน router


def test_vercel_schedule_points_at_the_cron_endpoint():
    path = Path(__file__).resolve().parents[1] / "vercel.json"
    if not path.exists():
        pytest.skip("ยังไม่มี vercel.json")
    schedules = json.loads(path.read_text(encoding="utf-8")).get("schedules") or {}
    targets = [s for s in schedules.values() if s.get("path") == "/api/v1/internal/expire-orders"]
    assert targets, "vercel.json ต้องมี schedule ที่ชี้ไป /api/v1/internal/expire-orders"
    assert all(t.get("requestMethod", "POST") == "POST" and "jitter" not in t for t in targets)  # Hobby ห้ามตั้ง jitter


# ---------- จุดตรวจตอนเปิดดูของร้านและแอดมิน ----------
def role_client(monkeypatch, role):
    from app.api.v1 import admin as admin_router, shop as shop_router
    from app.services import admin_service, auth_service, shop_service
    seen = []

    async def fake_expire(**kw):
        seen.append(kw)
        return []

    async def fake_shop_orders(*a, **kw):
        return {"items": []}

    async def fake_admin_orders(*a, **kw):
        return {"items": []}

    monkeypatch.setattr(shop_router, "expire_overdue_orders", fake_expire)
    monkeypatch.setattr(admin_router, "expire_overdue_orders", fake_expire)
    monkeypatch.setattr(shop_service, "shop_orders", fake_shop_orders)
    monkeypatch.setattr(admin_service, "admin_orders", fake_admin_orders)
    app = FastAPI()
    app.include_router(shop_router.router, prefix="/api/v1")
    app.include_router(admin_router.router, prefix="/api/v1")
    app.dependency_overrides[auth_service.get_current_user] = lambda: SimpleNamespace(user_id=5, role=role)
    return TestClient(app), seen


@pytest.mark.parametrize("role, expected", [("owner", [{"shop_id": 3}]), ("admin", [{"shop_id": 3}]), ("customer", [])])
def test_shop_order_list_expires_overdue_orders_first(monkeypatch, role, expected):
    client, seen = role_client(monkeypatch, role)
    assert client.get("/api/v1/shops/3/orders").status_code == 200
    assert seen == expected


@pytest.mark.parametrize("role, expected", [("admin", [{}]), ("owner", []), ("customer", [])])
def test_admin_order_list_expires_overdue_orders_first(monkeypatch, role, expected):
    client, seen = role_client(monkeypatch, role)
    assert client.get("/api/v1/admin/orders").status_code == 200
    assert seen == expected
