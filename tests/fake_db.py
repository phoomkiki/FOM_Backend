"""ฐานข้อมูลจำลองในหน่วยความจำ ทำตัวเหมือนฟังก์ชันใน app/services/data_api.py
(get_one / select_rows / insert_rows / patch_rows) รองรับตัวกรอง eq, in, is.null, lt, lte, gt, gte"""
from datetime import datetime, timezone

from fastapi import HTTPException

PK = {
    "orders": "order_id", "order_items": "order_item_id", "payments": "payment_id",
    "order_status_logs": "log_id", "order_item_options": "order_item_option_id",
    "recommendation_logs": "log_id",
}


def _dt(x):
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _match(actual, op, raw):
    if op == "is":
        return actual is None if raw == "null" else False
    if actual is None:
        return False
    if op == "eq":
        return str(actual).lower() == raw.lower()
    if op == "in":
        return str(actual) in set(raw.strip("()").split(","))
    if op in ("lt", "lte", "gt", "gte"):
        a, b = _dt(actual), _dt(raw)
        if a is None or b is None:
            a, b = _num(actual), _num(raw)
        if a is None or b is None:
            a, b = str(actual), raw
        return {"lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]
    raise AssertionError(f"ฐานข้อมูลจำลองไม่รองรับตัวกรอง {op}.{raw}")


class FakeDB:
    def __init__(self, tables=None):
        self.t = {k: [dict(r) for r in v] for k, v in (tables or {}).items()}
        self.errors = {}      # (op, table) -> HTTPException ที่จะโยนเมื่อเรียก
        self.on_patch = None  # callback(table, filters, body) ก่อนอัปเดตจริง ไว้จำลองการชนกันของสองคำขอ

    def fail(self, op, table, status=502, detail="database down"):
        self.errors[(op, table)] = HTTPException(status, detail)

    def _raise(self, op, table):
        if (op, table) in self.errors:
            raise self.errors[(op, table)]

    def _rows(self, table, filters):
        rows = self.t[table]
        for col, cond in (filters or {}).items():
            op, _, raw = cond.partition(".")
            rows = [r for r in rows if _match(r.get(col), op, raw)]
        return rows

    async def select_rows(self, table, *, select="*", filters=None, order=None, limit=100, offset=0):
        self._raise("select", table)
        rows = [dict(r) for r in self._rows(table, filters)]
        for spec in reversed((order or "").split(",") if order else []):
            col, _, direction = spec.partition(".")
            rows.sort(key=lambda r: (r.get(col) is None, r.get(col)), reverse=(direction == "desc"))
        return rows[offset:offset + limit]

    async def get_one(self, table, filters, select="*"):
        rows = await self.select_rows(table, filters=filters, limit=1)
        return rows[0] if rows else None

    async def insert_rows(self, table, rows):
        self._raise("insert", table)
        out = []
        for row in rows if isinstance(rows, list) else [rows]:
            row = dict(row)
            pk = PK.get(table)
            if pk and pk not in row:
                row[pk] = len(self.t.setdefault(table, [])) + 1
            if table == "orders":
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            self.t.setdefault(table, []).append(row)
            out.append(dict(row))
        return out

    async def patch_rows(self, table, filters, body):
        self._raise("patch", table)
        if self.on_patch:
            self.on_patch(table, filters, body)
        rows = self._rows(table, filters)
        for r in rows:
            r.update(body)
        return [dict(r) for r in rows]


def wire(monkeypatch, db, *modules):
    """ให้โมดูลที่ import ฟังก์ชันจาก data_api มาใช้ฐานข้อมูลจำลองแทน"""
    for m in modules:
        for name in ("get_one", "select_rows", "insert_rows", "patch_rows"):
            if hasattr(m, name):
                monkeypatch.setattr(m, name, getattr(db, name))
