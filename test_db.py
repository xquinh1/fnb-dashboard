"""File test tạm cho assistant/db.py. Chạy: python test_db.py"""
import os

from dotenv import load_dotenv

from assistant.db import run_sql

CASES = [
    ("0. đang kết nối vào đâu, bằng user nào", "SELECT current_database(), current_user, inet_server_addr()"),
    ("1. SELECT bình thường", "SELECT * FROM menu"),
    ("2. khoảng trắng + chữ thường + ;", "  select count(*) from orders;  "),
    ("3. bảng lớn -> phải cắt còn 500", "SELECT * FROM orders"),
    ("4. DELETE -> phải bị chặn", "DELETE FROM orders"),
    ("5. hai câu lệnh -> phải bị chặn", "SELECT 1; DELETE FROM orders"),
    ("6. chạy quá lâu -> phải timeout", "SELECT pg_sleep(10)"),
    ("7. comment cuối câu (câu hỏi 1)", "SELECT * FROM menu -- lấy toàn bộ menu"),
    ("8. selectx (câu hỏi 4)", "selectx * from menu"),
    ("9. đọc information_schema", "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'public'"),
]


def main() -> None:
    load_dotenv()
    dsn = os.environ["NEON_FNB_READER_URL"]

    for name, sql in CASES:
        print(f"\n=== {name}\n    SQL: {sql!r}")
        try:
            columns, rows = run_sql(dsn, sql)
            print(f"    OK: {len(rows)} dòng, cột = {columns}")
            if rows:
                print(f"    dòng đầu: {rows[0]}")
        except Exception as e:
            print(f"    LỖI {type(e).__name__}: {str(e).strip()}")


if __name__ == "__main__":
    main()
