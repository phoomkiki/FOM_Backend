"""ทดสอบการสร้างออเดอร์ (create_order) และจุดตรวจ QR หมดอายุในรายการ/รายละเอียดออเดอร์
ใช้ฐานข้อมูลจำลอง ไม่ยิง Supabase จริง และไม่ต้องใช้ OrderCreate จริง (ฟังก์ชันอ่านแค่ attribute)"""
import asyncio
import re
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from fake_db import FakeDB, wire
from app.services import order_service as os_
from app.services import payment_service as ps

USER = NS(user_id=10, role="customer")


def menu(menu_id, price, *, shop_id=1, available=True, deleted=None):
    return {"menu_id": menu_id, "shop_id": shop_id, "menu_name": f"เมนู{menu_id}", "price": price,
            "is_available": available, "deleted_at": deleted}


def tables(**over):
    t = {
        "addresses": [{"address_id": 1, "user_id": 10, "label": "บ้าน", "phone": "0811111111",
                       "address_text": "99 หมู่ 1", "landmark": "ตึกแดง", "latitude": 13.7, "longitude": 100.5},
                      {"address_id": 2, "user_id": 11, "label": "ของคนอื่น", "phone": "0822222222",
                       "address_text": "x", "landmark": None, "latitude": None, "longitude": None}],
        "shops": [{"shop_id": 1, "is_open": True, "min_order_amount": 0, "delivery_fee": 10, "promptpay_id": "0812345678"},
                  {"shop_id": 3, "is_open": False, "min_order_amount": 0, "delivery_fee": 0, "promptpay_id": "0812345678"}],
        "menus": [menu(1, 55), menu(2, 30), menu(3, 70, available=False), menu(4, 40, shop_id=2),
                  menu(5, 60, deleted="2026-01-01T00:00:00Z")],
        "option_groups": [], "options": [], "orders": [], "order_items": [], "order_item_options": [],
        "order_status_logs": [], "payments": [],
    }
    t.update(over)
    return t


def option_tables():
    return dict(
        option_groups=[{"option_group_id": 1, "menu_id": 1, "group_name": "ท็อปปิ้ง", "is_required": True, "max_select": 1},
                       {"option_group_id": 2, "menu_id": 2, "group_name": "ของเมนู 2", "is_required": False, "max_select": 2}],
        options=[{"option_id": 1, "option_group_id": 1, "option_name": "ไข่ดาว", "extra_price": 10, "is_available": True},
                 {"option_id": 2, "option_group_id": 1, "option_name": "ไข่เจียว", "extra_price": 15, "is_available": True},
                 {"option_id": 3, "option_group_id": 1, "option_name": "หมด", "extra_price": 5, "is_available": False},
                 {"option_id": 4, "option_group_id": 2, "option_name": "ของเมนู 2", "extra_price": 5, "is_available": True}],
    )


class Env:
    def __init__(self, monkeypatch, **over):
        self.db = FakeDB(tables(**over))
        self.marked = []
        wire(monkeypatch, self.db, os_, ps)

        async def mark_ordered(user_id, shop_id, menu_ids, order_id):
            self.marked.append((user_id, shop_id, menu_ids, order_id))
            return 0

        monkeypatch.setattr(os_, "mark_ordered", mark_ordered)
        monkeypatch.setattr(ps.settings, "demo_promptpay_id", None, raising=False)

    def create(self, items, **kw):
        payload = NS(address_id=kw.get("address_id", 1), shop_id=kw.get("shop_id", 1), note=kw.get("note"), items=items)
        return asyncio.run(os_.create_order(payload, USER))

    def rejected(self, items, status, **kw):
        with pytest.raises(HTTPException) as exc:
            self.create(items, **kw)
        assert exc.value.status_code == status
        assert self.db.t["orders"] == [] and self.db.t["order_items"] == []  # ไม่มีออเดอร์ค้างในฐานข้อมูล
        return exc.value.detail


def item(menu_id, qty=1, option_ids=None, note=None):
    return NS(menu_id=menu_id, quantity=qty, option_ids=option_ids, note=note)


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


# ---------- สร้างสำเร็จ ----------
def test_creates_order_with_server_side_totals(env):
    out = env.create([item(1, 2, note="ไม่ใส่ผัก"), item(2, 1)], note="ฝากถึงร้าน")
    row = env.db.t["orders"][0]
    assert Decimal(row["food_total"]) == 140 and Decimal(row["delivery_fee"]) == 10 and Decimal(row["total_amount"]) == 150
    assert row["status"] == "pending_payment" and row["user_id"] == 10 and row["shop_id"] == 1 and row["address_id"] == 1
    assert re.fullmatch(r"[0-9A-F]{10}", row["order_no"])
    assert (row["delivery_label"], row["delivery_phone"], row["delivery_address_text"], row["delivery_landmark"]) == (
        "บ้าน", "0811111111", "99 หมู่ 1", "ตึกแดง")  # เก็บสำเนาที่อยู่ ณ ตอนสั่ง
    assert out["order_id"] == row["order_id"]
    assert [(i["menu_id"], i["quantity"]) for i in out["items"]] == [(1, 2), (2, 1)]
    rows = env.db.t["order_items"]
    assert [(r["menu_name"], Decimal(r["unit_price"]), Decimal(r["line_total"]), r["note"]) for r in rows] == [
        ("เมนู1", 55, 110, "ไม่ใส่ผัก"), ("เมนู2", 30, 30, None)]
    (log,) = env.db.t["order_status_logs"]
    assert (log["from_status"], log["to_status"], log["actor_type"], log["actor_user_id"], log["reason"]) == (
        None, "pending_payment", "customer", 10, "ฝากถึงร้าน")


def test_order_response_includes_the_payment_qr(env):
    out = env.create([item(1, 2), item(2, 1)])
    p = out["payment"]
    assert out["payment_error"] is None
    assert Decimal(p["amount"]) == 150 and p["status"] == "waiting_slip" and p["payee_is_demo"] is False
    assert "5406150.00" in p["qr_payload"] and p["qr_payload"].endswith(p["qr_payload"][-4:])
    assert p["qr_image_png"].startswith("data:image/png;base64,") and p["qr_svg"].startswith("<svg")
    (pay,) = env.db.t["payments"]
    assert pay["order_id"] == out["order_id"] and pay["status"] == "waiting_slip" and Decimal(pay["amount"]) == 150


def test_menus_recommended_before_are_marked_as_ordered(env):
    out = env.create([item(1), item(2)])
    assert env.marked == [(10, 1, [1, 2], out["order_id"])]


def test_delivery_fee_is_added_once_to_the_total(env):
    env.create([item(1, 3)])
    row = env.db.t["orders"][0]
    assert Decimal(row["food_total"]) == 165 and Decimal(row["total_amount"]) == 175


# ---------- ตัวเลือกเมนู ----------
def test_option_prices_are_added_per_unit(monkeypatch):
    env = Env(monkeypatch, **option_tables())
    env.create([item(1, 2, option_ids=[1]), item(2)])
    rows = env.db.t["order_items"]
    assert Decimal(rows[0]["line_total"]) == (55 + 10) * 2 and Decimal(rows[1]["line_total"]) == 30
    (opt,) = env.db.t["order_item_options"]
    assert (opt["order_item_id"], opt["option_id"], opt["option_name"], Decimal(opt["extra_price"])) == (rows[0]["order_item_id"], 1, "ไข่ดาว", 10)
    assert Decimal(env.db.t["orders"][0]["food_total"]) == 160


@pytest.mark.parametrize("option_ids, fragment", [
    (None, "ท็อปปิ้ง"),        # กลุ่มบังคับแต่ไม่เลือก
    ([1, 2], "ท็อปปิ้ง"),      # เลือกเกิน max_select
    ([3], None),              # ตัวเลือกหมด (is_available = false)
    ([4], None),              # ตัวเลือกของเมนูอื่น
    ([99], None),             # ไม่มีอยู่จริง
])
def test_invalid_options_are_rejected(monkeypatch, option_ids, fragment):
    env = Env(monkeypatch, **option_tables())
    detail = env.rejected([item(1, 1, option_ids=option_ids)], 422)
    if fragment:
        assert fragment in detail


# ---------- ตรวจสอบเงื่อนไขก่อนสร้าง ----------
def test_address_must_belong_to_the_user(env):
    env.rejected([item(1)], 422, address_id=2)
    env.rejected([item(1)], 422, address_id=99)


def test_closed_shop_cannot_take_orders(env):
    assert "not accepting" in env.rejected([item(1)], 409, shop_id=3)


@pytest.mark.parametrize("menu_id", [3, 4, 5, 99])  # ปิดขาย / ร้านอื่น / ถูกลบ / ไม่มีอยู่
def test_unavailable_menus_are_rejected(env, menu_id):
    env.rejected([item(1), item(menu_id)], 422)


def test_minimum_order_amount_is_enforced(monkeypatch):
    shops = tables()["shops"]
    shops[0]["min_order_amount"] = 100
    env = Env(monkeypatch, shops=shops)
    env.rejected([item(2, 2)], 422)          # 60 < 100
    env.create([item(2, 4)])                 # 120 >= 100 ผ่าน


# ---------- ช่องทางรับเงิน ----------
def test_demo_promptpay_id_is_used_when_the_shop_has_none(monkeypatch):
    shops = tables()["shops"]
    shops[0]["promptpay_id"] = None
    env = Env(monkeypatch, shops=shops)
    monkeypatch.setattr(ps.settings, "demo_promptpay_id", "0899999999", raising=False)
    out = env.create([item(1)])
    assert out["payment"]["payee_is_demo"] is True and "0066899999999" in out["payment"]["qr_payload"]


@pytest.mark.parametrize("promptpay_id", [None, "12345"])  # ไม่มีเลย / รูปแบบผิด
def test_order_is_refused_before_creation_when_payment_is_impossible(monkeypatch, promptpay_id):
    shops = tables()["shops"]
    shops[0]["promptpay_id"] = promptpay_id
    env = Env(monkeypatch, shops=shops)
    env.rejected([item(1)], 422)


def test_order_survives_a_payment_creation_failure(env):
    env.db.fail("insert", "payments")
    out = env.create([item(1)])
    assert out["payment"] is None and out["payment_error"]
    assert len(env.db.t["orders"]) == 1 and env.db.t["payments"] == []


# ---------- ตรวจ QR หมดอายุตอนเปิดดู ----------
def test_my_orders_expires_the_users_overdue_orders_first(monkeypatch):
    env = Env(monkeypatch)
    env.db.t["orders"] = [{"order_id": 1, "user_id": 10, "status": "pending_payment", "created_at": "2026-12-01T10:00:00+00:00"},
                          {"order_id": 2, "user_id": 11, "status": "paid", "created_at": "2026-12-02T10:00:00+00:00"}]
    calls = []

    async def fake_expire(**kw):
        calls.append(kw)
        env.db.t["orders"][0]["status"] = "cancelled"
        return [1]

    monkeypatch.setattr(os_, "expire_overdue_orders", fake_expire)
    out = asyncio.run(os_.my_orders(None, 30, 0, USER))
    assert calls == [{"user_id": 10}]
    assert [(o["order_id"], o["status"]) for o in out["items"]] == [(1, "cancelled")]


def test_get_order_returns_the_cancelled_state_when_it_just_expired(monkeypatch):
    env = Env(monkeypatch)
    env.db.t["orders"] = [{"order_id": 1, "user_id": 10, "status": "pending_payment", "created_at": "2026-12-01T10:00:00+00:00"}]
    calls = []

    async def owned(order_id, user):
        return dict(env.db.t["orders"][0])

    async def fake_expire(**kw):
        calls.append(kw)
        env.db.t["orders"][0]["status"] = "cancelled"
        return [1]

    monkeypatch.setattr(os_, "owned_order", owned)
    monkeypatch.setattr(os_, "expire_overdue_orders", fake_expire)
    out = asyncio.run(os_.get_order(1, USER))
    assert calls == [{"order_id": 1}] and out["status"] == "cancelled"


def test_get_order_skips_the_check_for_orders_that_are_not_pending(monkeypatch):
    env = Env(monkeypatch)
    env.db.t["orders"] = [{"order_id": 1, "user_id": 10, "status": "paid", "created_at": "2026-12-01T10:00:00+00:00"}]
    calls = []

    async def owned(order_id, user):
        return dict(env.db.t["orders"][0])

    async def fake_expire(**kw):
        calls.append(kw)
        return []

    monkeypatch.setattr(os_, "owned_order", owned)
    monkeypatch.setattr(os_, "expire_overdue_orders", fake_expire)
    assert asyncio.run(os_.get_order(1, USER))["status"] == "paid" and calls == []
