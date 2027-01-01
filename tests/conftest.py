"""ให้ไฟล์เทสต์ import ตัวช่วยในโฟลเดอร์ tests (เช่น fake_db) ได้ ไม่ว่า tests จะเป็นแพ็กเกจหรือไม่"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
