# FOMBackend

Backend (FastAPI) ของระบบสั่งอาหารร้านอาหารในชุมชนผ่าน LINE MINI App

- ล็อกอินด้วย LINE (ยืนยัน ID Token) และออก JWT ของระบบเอง
- ข้อมูลทั้งหมดอยู่ใน Supabase และเข้าถึงผ่าน **Supabase Data API (PostgREST over HTTPS)** ด้วย server key
- สั่งอาหาร ชำระเงินด้วย PromptPay QR และส่งสลิปให้แอดมินตรวจ
- แนะนำเมนูให้ลูกค้าด้วยโมเดล Logistic Regression ที่ฝึกจากประวัติการสั่ง (โค้ดฝึกอยู่ในโฟลเดอร์ `model/`)
- deploy บน Vercel (frontend อยู่ใน repo แยก)

> SQLAlchemy models ใน `app/models` เก็บไว้เป็นเอกสารของ schema และสำหรับงานดูแลฐานข้อมูลโดยตรงเท่านั้น
> API ตอนรันจริงไม่ต้องใช้ `DATABASE_URL`

## โครงสร้างโปรเจกต์

```
app/
  main.py                        FastAPI app และ CORS
  api/router.py, api/v1/         controller แยกตามโดเมน
  core/                          config, security, logging, response envelope
  schemas/                       Pydantic schemas
  services/                      business logic
    data_api.py                  PostgREST client (get_one / select_rows / insert_rows / patch_rows)
    payment_service.py, payment_qr.py            สร้างและตรวจการชำระเงิน, วาดรูป QR
    recommender.py, recommendation_service.py    ระบบแนะนำเมนู (numpy ล้วน)
    recommender_params.py                        ค่าโมเดลที่ฝึกแล้ว (สร้างโดย model.export_params)
    order_expiry_service.py                      ยกเลิกออเดอร์อัตโนมัติเมื่อ QR หมดอายุ
model/                           ฝึก/ประเมินโมเดล รันในเครื่องเท่านั้น ไม่ถูก deploy
  sql/                           SQL ที่ต้องรันใน Supabase (view menu_sales ฯลฯ)
migrations/                      Alembic (ดูคำเตือนด้านล่าง)
tests/                           pytest (ใช้ข้อมูลจำลอง ไม่ยิง Supabase จริง)
docs/                            API-FLOW.md, DB-ALIGNMENT.md, SERVICE-STRUCTURE.md
```

## ติดตั้งและรันในเครื่อง (PowerShell)

ใช้ Python 3.11 ขึ้นไป (Vercel ใช้ 3.12) จะสร้างด้วย `venv` หรือ conda ก็ได้

```powershell
cd <โฟลเดอร์ของ repo นี้>
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

คัดลอก `.env.example` เป็น `.env` แล้วกรอกค่าในเครื่อง **ห้าม commit `.env` และห้ามส่งค่า secret ให้ใคร**

### ตัวแปรสภาพแวดล้อม (env)

| ตัวแปร | จำเป็น | ความหมาย |
|---|---|---|
| `SUPABASE_URL` | ใช่ | Project URL จาก Supabase → Project Settings → API |
| `SUPABASE_SECRET_KEY` | ใช่ | server key ของ Supabase (หรือใช้ชื่อเดิม `SUPABASE_SERVICE_ROLE_KEY`) ห้ามใส่ใน frontend |
| `LINE_CHANNEL_ID` | ใช่ | Channel ID ของ LINE MINI App ใช้ยืนยัน ID Token |
| `JWT_SECRET` | ใช่ | คีย์เซ็น JWT แบบสุ่ม ยาวอย่างน้อย 32 ตัวอักษร (ถ้าสั้นหรือเป็นค่าเริ่มต้น API จะปฏิเสธการล็อกอิน) |
| `FRONTEND_URL` | แนะนำ | origin ของ frontend ที่ deploy แล้ว สำหรับ CORS (ใส่โดเมนล้วน ไม่มี `/` ท้ายและไม่มี path) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | ไม่ | อายุ access token (ค่าเริ่มต้น 60) |
| `DEMO_PROMPTPAY_ID` | ไม่ | เบอร์ PromptPay ทดสอบ ใช้แทนเมื่อร้านยังไม่ตั้ง `promptpay_id` (ดูหัวข้อ QR) **ใช้เฉพาะ demo** |
| `CRON_SECRET` | สำหรับตัวตั้งเวลา | สตริงสุ่มอย่างน้อย 16 ตัวอักษร ใช้ป้องกัน `POST /internal/expire-orders` (Vercel ส่งค่านี้มาใน `Authorization: Bearer ...` ให้เอง) ถ้าไม่ตั้ง endpoint นี้จะตอบ 503 |
| `DATABASE_URL` | ไม่ | ใช้เฉพาะงาน SQLAlchemy/Alembic โดยตรง ไม่จำเป็นตอนรัน API |

### รัน server

```powershell
python -m uvicorn app.main:app --reload
```

ใช้ `python -m uvicorn` แทน `uvicorn` ตรง ๆ เพื่อเลี่ยงปัญหาตัวเปิดที่ชี้ไป environment เดิมที่ไม่มีแล้ว

- Swagger UI: http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health

### รันเทสต์

```powershell
python -m pytest
```

## ภาพรวม API

ทุกเส้นทางอยู่ใต้ `/api/v1` และต้องส่ง `Authorization: Bearer <access_token>` (ยกเว้นล็อกอิน เมนู หมวดหมู่ และแท็กที่เปิดอ่านได้โดยไม่ต้องล็อกอิน) response ผ่าน `ResponseEnvelopeMiddleware` ดูรูปแบบที่ `app/core/response.py` ตัวอย่างข้างล่างเป็นเนื้อหาภายใน

| กลุ่ม | เส้นทางหลัก |
|---|---|
| ล็อกอิน | `POST /auth/line` (`{ "id_token": "..." }` → `access_token`), `GET /auth/me`, `POST /auth/logout` (client ต้องทิ้ง token เอง ระบบไม่เพิกถอน JWT ฝั่ง server) |
| ออเดอร์ | `POST /orders`, `GET /orders/mine`, `GET /orders/{order_id}`, `PATCH /orders/{order_id}/status` |
| ชำระเงิน | `POST /payments`, `GET /orders/{order_id}/payment-qr`, `POST /payments/{payment_id}/slip`, `GET /payments/mine`, แอดมิน: `GET /admin/payments`, `PATCH /admin/payments/{payment_id}/review` |
| แนะนำเมนู | `GET /shops/{shop_id}/recommendations?limit=5&new_only=false` |
| ตั้งเวลา | `POST /internal/expire-orders` (ซ่อนจาก `/docs` ต้องมี `CRON_SECRET`) เรียกโดย Vercel Schedules เท่านั้น |
| อื่น ๆ | โปรไฟล์ ที่อยู่ ร้าน เมนูและตัวเลือก แท็ก การจัดส่ง คืนเงิน ความเป็นส่วนตัว แอดมิน ดูครบที่ `/docs` และ `docs/API-FLOW.md` |

### สิทธิ์ผู้ใช้

ตาราง `users` ไม่มีคอลัมน์ `role` สิทธิ์คำนวณตอนเรียก API

- **customer**: ผู้ใช้ทั่วไป (สร้างอัตโนมัติเมื่อล็อกอิน LINE ครั้งแรก client เลือกเองไม่ได้)
- **owner**: ผู้ใช้ที่เป็น `shops.owner_id` ของร้านนั้น
- **admin**: ล็อกอินด้วยอีเมล/รหัสผ่านของ Supabase Auth ที่ผูกกับ `users.auth_id` และมี `app_metadata.role = admin`

## การชำระเงินด้วย PromptPay QR

ขั้นตอน: สร้างออเดอร์ → ได้ QR ทันที → ลูกค้าโอนแล้วส่งสลิป → แอดมินตรวจ → ออเดอร์เป็น `paid`

สถานะ: ออเดอร์ `pending_payment` / payment `waiting_slip` → ส่งสลิป `manual_check` → แอดมินอนุมัติ `manual_passed` (ออเดอร์เป็น `paid`) หรือไม่อนุมัติ `manual_failed`

`POST /orders` จะสร้างแถวใน `payments` และส่ง QR กลับมาในก้อน `payment` เลย

```json
{
  "order_id": 123,
  "total_amount": "150",
  "items": [ ... ],
  "payment": {
    "payment_id": 45,
    "status": "waiting_slip",
    "amount": "150",
    "expires_at": "2026-12-30T10:15:00+00:00",
    "payee_is_demo": false,
    "qr_payload": "000201010212...6304ABCD",
    "qr_image_png": "data:image/png;base64,...",
    "qr_svg": "<svg ...>...</svg>"
  },
  "payment_error": null
}
```

- front เลือกใช้แบบใดแบบหนึ่ง: `qr_payload` (วาด QR เอง), `qr_image_png` (ใส่ `<img src>` ได้ทันที) หรือ `qr_svg` (ย่อขยายได้ มีพื้นหลังขาวเสมอ)
- ยอดเงินมาจาก `orders.total_amount` ฝั่ง server เสมอ ไม่รับจาก client
- QR หมดอายุใน **15 นาที** (`QR_TTL_MINUTES` ใน `payment_service.py`)
- ถ้าหน้าจอรีเฟรช ให้ดึง QR เดิมด้วย `GET /orders/{order_id}/payment-qr` (404 ยังไม่เคยสร้าง, 409 ออเดอร์ไม่ได้รอชำระแล้วหรือส่งสลิปแล้ว, 410 QR เพิ่งหมดอายุ)
- ถ้าสร้าง QR ไม่สำเร็จหลังสร้างออเดอร์แล้ว จะได้ `payment: null` พร้อมข้อความใน `payment_error` และเรียก `POST /payments` ซ้ำได้
- `POST /payments` ใช้สร้าง/ขอ QR ของออเดอร์เดิมได้เช่นกัน และตอนนี้ response มี `qr_image_png`, `qr_svg`, `payee_is_demo` เพิ่มจากเดิม
- บัญชีรับเงินคือ `shops.promptpay_id` ของร้าน ถ้าร้านไม่ตั้งไว้จะใช้ `DEMO_PROMPTPAY_ID` และ `payee_is_demo` เป็น `true` (front ควรแสดงป้ายเตือน) ถ้าไม่มีทั้งสองอย่างหรือรูปแบบ ID ผิด `POST /orders` จะตอบ 422 **ก่อน** สร้างออเดอร์

> **ตอนใช้งานจริงให้ลบ `DEMO_PROMPTPAY_ID` ออกจาก `.env` และ Vercel** ไม่เช่นนั้นร้านที่ลืมตั้ง `promptpay_id` จะรับเงินเข้าบัญชีทดสอบ

## ยกเลิกออเดอร์อัตโนมัติเมื่อ QR หมดอายุ

กติกาอยู่ใน `app/services/order_expiry_service.py`

| สถานการณ์ | ผล |
|---|---|
| ออเดอร์ `pending_payment` และ QR (payment `waiting_slip`) เลย `qr_expires_at` | payment เป็น `expired` ออเดอร์เป็น `cancelled` (`cancelled_by = "system"`, `cancel_reason = "Payment QR expired"`) และบันทึก `order_status_logs` |
| ออเดอร์ `pending_payment` ที่ไม่มีแถว payment เลย (สร้าง QR ไม่สำเร็จ หรือเป็นออเดอร์เก่า) | ยกเลิกเมื่อผ่าน 30 นาทีนับจากสร้างออเดอร์ (`cancel_reason = "Payment was not started in time"`) |
| ลูกค้าส่งสลิปแล้ว (`manual_check`) หรือสถานะอื่น | ไม่แตะ ปล่อยให้แอดมินตรวจตามเดิม |

การอัปเดตทุกขั้นมีเงื่อนไขสถานะเดิม จึงปลอดภัยเมื่อชนกับการส่งสลิปหรือแอดมินอนุมัติพอดี รันซ้ำได้ และถ้ารอบก่อนทำค้างครึ่งทางรอบหน้าซ่อมให้เอง

ระบบทำงาน 2 ทางประกอบกัน

1. **ตรวจตอนมีคนเปิดดู:** `GET /orders/mine`, `GET /orders/{id}`, `GET /orders/{id}/payment-qr`, `POST /payments`, `POST /payments/{id}/slip`, `GET /payments/mine`, `GET /shops/{id}/orders` (owner/admin), `GET /admin/orders`, `GET /admin/payments` คนที่เปิดดูจึงเห็นสถานะถูกต้องทันที
2. **งานตั้งเวลา:** `POST /api/v1/internal/expire-orders` กวาดทั้งระบบทุก 15 นาที (ตั้งค่าที่ `vercel.json` ดูหัวข้อ Deploy) ครั้งละไม่เกิน 50 ออเดอร์ ที่เหลือรอรอบหน้า

ผลต่อ frontend

- ไม่มี push แจ้งลูกค้า (ระบบมีแค่ LINE Login) front ให้ poll `GET /orders/{id}` ซึ่งจะได้ `status: "cancelled"`, `cancelled_by: "system"` และ `cancel_reason`
- หลังถูกยกเลิก ไม่ออก QR ใหม่ให้ออเดอร์เดิม ลูกค้าต้องสั่งใหม่
- ส่งสลิปหลังหมดอายุ ตอบ 410 และออเดอร์ถูกยกเลิกพร้อมกัน ส่วนการขอ QR หรือส่งสลิปของออเดอร์ที่ไม่ได้รอชำระแล้วตอบ 409
- QR PromptPay ที่ระบุยอดไม่หมดอายุที่ฝั่งธนาคาร ถ้าลูกค้าสแกนภาพเก่าแล้วโอนหลังออเดอร์ถูกยกเลิก ต้องคืนเงินผ่านกระบวนการ `refunds` ระบบนี้ป้องกันไม่ได้

## ระบบแนะนำเมนู

`GET /shops/{shop_id}/recommendations?limit=5&new_only=false` (ต้องล็อกอิน, `limit` 1-20)

```json
{
  "shop_id": 1,
  "strategy": "personalized",
  "new_only": false,
  "model_version": "lr_all-2026-11-14",
  "items": [
    { "rank": 1, "menu_id": 8, "menu_name": "...", "price": 80.0, "image_url": null, "score": -0.60 }
  ]
}
```

- `strategy`: `personalized` (ลูกค้ามีประวัติ) หรือ `popular_fallback` (ยังไม่มีประวัติ ได้เมนูขายดีของร้าน)
- `new_only=true` แนะนำเฉพาะเมนูที่ลูกค้ายังไม่เคยสั่ง
- `score` ของ `personalized` เป็นค่า logit (ติดลบได้) ใช้เทียบลำดับ ไม่ใช่เปอร์เซ็นต์ แสดงผลให้ดูตาม `rank`
- แนะนำเฉพาะเมนูของร้านที่เปิดขายอยู่ (`is_available`) และยังไม่ถูกลบ
- ทุกครั้งที่เรียกจะบันทึกลง `recommendation_logs` และเมื่อลูกค้าสร้างออเดอร์ที่มีเมนูนั้นภายใน 24 ชั่วโมง `is_ordered` จะเป็น `true` (ฟังก์ชัน `mark_ordered` ถูกเรียกใน `create_order`) ถ้าบันทึกไม่สำเร็จ คำแนะนำยังส่งตามปกติ

### หลักการทำงาน

ให้คะแนนเมนูในร้านด้วย Logistic Regression ฟีเจอร์ 6 ตัวต่อเมนู ได้แก่ ความคล้ายกับโปรไฟล์ของลูกค้ารายกลุ่ม 4 กลุ่ม (วัตถุดิบ วิธีปรุง รสชาติ ช่วงราคา `<50` / `50-70` / `>70`) จำนวนครั้งที่เคยสั่ง และความนิยมของเมนู โปรไฟล์ลูกค้าสร้างจากแท็กของเมนูที่เคยสั่ง (นับเฉพาะออเดอร์สถานะ `paid` ขึ้นไป)

ข้อมูลประวัติลูกค้า ยอดขาย (จาก view `menu_sales`) เมนูและแท็กอ่านสดจากฐานข้อมูลทุกครั้ง ยอดขายจึงอัปเดตทันทีโดยไม่ต้องฝึกโมเดลใหม่ ส่วนที่ต้องฝึกคือค่า coef 6 ตัว (ไม่ผูกกับรายชื่อแท็ก แท็กใหม่ที่อนุมัติแล้วใช้ได้ทันที) ตัวชี้วัดหลักที่ใช้เทียบวิธีคือ Hit@5

### ตั้งค่าครั้งแรก

รัน SQL ใน Supabase SQL Editor หนึ่งครั้ง: `model/sql/001_menu_sales_and_grants.sql` (สร้าง view `menu_sales` และให้สิทธิ์ service key กับ `recommendation_logs`) ถ้าไม่ได้รัน ระบบยังตอบได้ แต่ใช้ยอดขาย 0 และบันทึก log ไม่ได้

### ฝึกโมเดลใหม่ (เมื่อมีข้อมูลเพิ่มหรือเปลี่ยน)

```powershell
python -m pip install -r model/requirements.txt   # ครั้งแรกครั้งเดียว (numpy, scikit-learn, optuna)
python -m model.fetch_data                        # ดึงข้อมูลจาก Supabase + รายงานตรวจข้อมูล
python -m model.train                             # จูนและเทียบทุกวิธี พิมพ์ตารางผล
python -m model.export_params                     # เขียน app/services/recommender_params.py
git add app/services/recommender_params.py
```

- ข้อมูลที่ดึงมาเก็บที่ `model/data/` ซึ่งอยู่ใน `.gitignore` ห้าม commit
- ถ้าไม่มี `recommender_params.py` endpoint จะตอบ 503 (ส่วนอื่นของแอปไม่กระทบ)
- ตรวจกับฐานข้อมูลจริงโดยไม่ต้องล็อกอิน LINE (ไม่บันทึก log): `python -m model.smoke_recommend --user <user_id> --shop <shop_id>`
- ข้อมูลที่ใช้ฝึกอยู่ตอนนี้เป็นข้อมูล mock ควรฝึกใหม่เมื่อมีข้อมูลจริงและดูช่วงความเชื่อมั่นในตารางผลประกอบ

## Deploy บน Vercel

- Vercel เชื่อมกับ GitHub repo นี้ (branch `main`) push แล้ว build และ deploy อัตโนมัติ entry point คือ `app.main:app`
- Vercel ติดตั้ง dependency จาก `pyproject.toml` + `uv.lock` ด้วย `uv sync --locked` (ส่วน `requirements.txt` ใช้ในเครื่อง)
- `[tool.setuptools.packages.find] include = ["app*"]` ใน `pyproject.toml` ทำให้ build รวมเฉพาะโฟลเดอร์ `app/` (ไม่รวม `model/` และ `migrations/`) อย่าลบบรรทัดนี้
- ตั้ง env ที่ Vercel → Project Settings → Environment Variables ตามตารางด้านบน แล้ว **Redeploy** เพราะค่าใหม่มีผลกับ deployment ใหม่เท่านั้น
- แนะนำตั้ง Vercel Function Region ให้ใกล้ Supabase (ตอนนี้ Supabase อยู่ `ap-northeast-1` โตเกียว) เพื่อลดเวลาตอบ

### ตั้งเวลายกเลิกออเดอร์ (Vercel Schedules)

1. สร้าง `CRON_SECRET` แล้วตั้งใน Vercel (Project Settings → Environment Variables) และใน `.env` ถ้าอยากทดสอบในเครื่อง

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. เพิ่ม `schedules` ใน `vercel.json` (รวมกับ `regions` เดิมถ้ามี)

   ```json
   {
     "$schema": "https://openapi.vercel.sh/vercel.json",
     "schedules": {
       "expire-orders": {
         "schedule": "*/15 * * * *",
         "path": "/api/v1/internal/expire-orders",
         "requestMethod": "POST"
       }
     }
   }
   ```

3. commit, push แล้ว **Redeploy** (Vercel เก็บค่า `CRON_SECRET` ตอน deploy) ตรวจที่ Project → Schedules

ข้อควรรู้เกี่ยวกับแผน Hobby: Vercel Schedules ตั้งถี่สุดได้ทุก 15 นาที ต้อง **ไม่ใส่ `jitter`** และเวลารันคลาดเคลื่อนได้ในหน้าต่าง 15 นาที (ยังเป็น beta เงื่อนไขอาจเปลี่ยน ดูเอกสาร Vercel) ออเดอร์ที่ไม่มีใครเปิดดูจึงอาจค้างสถานะเดิมในฐานข้อมูลได้ราวครึ่งชั่วโมง ส่วนคนที่เปิดดูจะเห็นสถานะที่ถูกต้องเสมอ เพราะระบบตรวจตอนเปิดดู

ทดสอบเรียกเอง (PowerShell)

```powershell
Invoke-RestMethod -Method Post -Uri "https://<โดเมนของ back>/api/v1/internal/expire-orders" -Headers @{ Authorization = "Bearer <CRON_SECRET>" }
```

ตอบ `cancelled` (จำนวน) และ `order_ids` ที่ถูกยกเลิกในรอบนั้น

### เพิ่มหรือเปลี่ยน dependency

```powershell
# 1) แก้รายการ dependencies ใน pyproject.toml (และ requirements.txt สำหรับในเครื่อง)
python -m uv lock          # 2) อัปเดต uv.lock
python -m uv lock --check  # 3) ตรวจว่าตรงกัน
git add pyproject.toml uv.lock requirements.txt
```

ต้อง commit `pyproject.toml` กับ `uv.lock` พร้อมกันเสมอ ถ้าไม่ตรงกัน Vercel build ล้ม

## ข้อจำกัดที่ยังไม่ได้ทำ

- ออเดอร์ที่ QR หมดอายุถูกยกเลิกถาวร ไม่ออก QR ใหม่ให้ออเดอร์เดิม ลูกค้าต้องสั่งใหม่
- ตัวตั้งเวลาบน Vercel Hobby รันถี่สุดทุก 15 นาที (และยังเป็น beta) ออเดอร์ที่ไม่มีใครเปิดดูอาจค้างสถานะเดิมในฐานข้อมูลได้ชั่วคราว
- การอัปโหลดรูป (สลิป หลักฐานการส่ง) ยังใช้งานไม่ได้ `POST /payments/{payment_id}/slip` รับเป็น `slip_image_url`

## ปัญหาที่พบบ่อย

| อาการ | สาเหตุ / วิธีแก้ |
|---|---|
| `Fatal error in launcher` ตอนรัน `uvicorn` | ตัวเปิดชี้ไป environment เดิม ใช้ `python -m uvicorn ...` |
| Vercel build ล้ม: lockfile needs to be updated | `pyproject.toml` กับ `uv.lock` ไม่ตรงกัน รัน `python -m uv lock` แล้ว commit ทั้งสองไฟล์ |
| Vercel build ล้ม: Multiple top-level packages discovered | มีโฟลเดอร์ระดับบนเพิ่ม ให้คง `include = ["app*"]` ใน `pyproject.toml` |
| ล็อกอินได้ 503 `session signing is not configured securely` | `JWT_SECRET` ยังเป็นค่าเริ่มต้นหรือสั้นกว่า 32 ตัวอักษร |
| API ตอบ 502 `Supabase rejected the server-side database request` | service key ไม่มีสิทธิ์ในตารางนั้น ดู `supabase_grant_service_role.sql` |
| `POST /orders` ตอบ 422 `Shop has not configured a PromptPay ID` | ตั้ง `shops.promptpay_id` ของร้าน หรือ `DEMO_PROMPTPAY_ID` (เฉพาะ demo) |
| `GET /shops/{id}/recommendations` ตอบ 503 | ยังไม่ได้รัน `python -m model.export_params` และ commit `recommender_params.py` |
| front เรียก API แล้วติด CORS | ตั้ง `FRONTEND_URL` ให้ตรงกับ origin ของ frontend แล้ว Redeploy |
| `git push` ขึ้น Authentication failed | GitHub ไม่รับรหัสผ่านแล้ว ใช้ `gh auth login` หรือ Personal Access Token |
| `POST /internal/expire-orders` ตอบ 503 | ยังไม่ได้ตั้ง `CRON_SECRET` (ตั้งแล้วต้อง Redeploy) |
| `POST /internal/expire-orders` ตอบ 401 | `Authorization` ไม่ตรงกับ `CRON_SECRET` ที่ deployment ปัจจุบัน ตั้งใหม่แล้ว Redeploy |
| Deploy ล้มหลังเพิ่ม `schedules` | แผน Hobby ตั้งถี่สุด 15 นาที และห้ามใส่ `jitter` ตรวจ `vercel.json` |
| ออเดอร์ที่ QR หมดอายุยังขึ้น `pending_payment` | ตัวตั้งเวลายังไม่รัน/ยังไม่มีใครเปิดดู ลองเรียก `GET /orders/{id}` หรือ `POST /internal/expire-orders` เอง |

## ฐานข้อมูลและความปลอดภัย

API ใช้ server key เข้าถึง Supabase Data API ซึ่ง **ข้าม Row Level Security** จึงต้องเก็บไว้ฝั่ง server เท่านั้น ห้ามส่งให้ client และการตรวจสิทธิ์ทั้งหมดทำใน FastAPI ผู้ใช้ใหม่ที่ล็อกอิน LINE ถูกบันทึกเป็นแถวใน `public.users` (ตรวจว่า `line_user_id` เป็น UNIQUE และ `display_name` เป็น NOT NULL และ service key มีสิทธิ์ในตารางที่ใช้) แอปไม่แก้ schema ให้เอง สิ่งที่ต้องรันใน Supabase ด้วยตนเองมีเฉพาะไฟล์ SQL ที่ระบุใน README นี้ และ `supabase_*.sql` ที่อยู่ใน repo

## คำเตือนเรื่อง migration

ไฟล์ใน `migrations/versions/` (เช่น `0001_initial.py`) สร้างตารางทั้งหมดจากศูนย์ แต่ Supabase project จริงมีตารางเหล่านี้อยู่แล้ว **ห้ามรัน `alembic upgrade head` กับฐานข้อมูลนี้** การทำงานของ API ไม่ต้องใช้ migration
