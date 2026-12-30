"""สร้างรูป QR (PNG / SVG) จาก payload ของ PromptPay

payload สร้างโดย app.services.common._promptpay_payload (ทดสอบ CRC และยอดเงินไว้แล้ว)
ไฟล์นี้ทำแค่ "วาด" payload นั้นเป็นรูป ไม่ยุ่งกับเงินหรือฐานข้อมูล
"""
from __future__ import annotations

import base64
import io
import re

import qrcode
from qrcode.constants import ERROR_CORRECT_M
from qrcode.image.svg import SvgPathImage

# border=4 คือ quiet zone ขั้นต่ำที่มาตรฐาน QR กำหนด แอปธนาคารบางตัวสแกนไม่ติดถ้าขอบน้อยกว่านี้
BOX_SIZE = 10
BORDER = 4


def _make(payload: str) -> qrcode.QRCode:
    if not payload:
        raise ValueError("QR payload must not be empty")
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=BOX_SIZE, border=BORDER)
    qr.add_data(payload)
    qr.make(fit=True)
    return qr


def png_data_uri(payload: str) -> str:
    """รูป PNG ขาว-ดำ เป็น data URI ใส่ <img src="..."> ได้ทันที"""
    buf = io.BytesIO()
    _make(payload).make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def svg_string(payload: str) -> str:
    """รูป SVG แบบย่อ/ขยายได้ตามกรอบ (ไม่ล็อกขนาด) มีพื้นหลังขาวเสมอ
    กันกรณีหน้า front เป็นธีมมืดแล้วสี่เหลี่ยมสีดำกลืนกับพื้นหลังจนสแกนไม่ได้"""
    svg = _make(payload).make_image(image_factory=SvgPathImage).to_string().decode("utf-8")
    svg = re.sub(r'<svg width="[^"]*" height="[^"]*" ', '<svg ', svg, count=1)
    svg = svg.replace('viewBox=', 'shape-rendering="crispEdges" viewBox=', 1)
    return re.sub(r'(<svg[^>]*>)', r'\1<rect width="100%" height="100%" fill="#ffffff"/>', svg, count=1)


def qr_images(payload: str) -> dict:
    return {"qr_image_png": png_data_uri(payload), "qr_svg": svg_string(payload)}
