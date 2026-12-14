"""Tạo ngữ cảnh cho LLM: cấu trúc database (lấy tự động) + ghi chú nghiệp vụ (viết tay)."""
import json
import os
from pathlib import Path

from assistant.db import run_sql

SCHEMA_SQL = """
SELECT table_name, column_name, data_type, ordinal_position
FROM information_schema.columns
WHERE table_schema = 'public'
"""
MAX_COLUMNS = 2000


def load_dataset(dataset_dir: str) -> dict:
    """Đọc config.json + notes.md, lấy dsn từ biến môi trường. Trả về {'name', 'dsn', 'notes'}."""
    folder = Path(dataset_dir)
    config = json.loads((folder / "config.json").read_text(encoding="utf-8"))

    env_name = config["dsn_env"]
    dsn = os.environ.get(env_name)
    if not dsn:
        raise RuntimeError(
            f"Dataset '{folder.name}': chưa đặt biến môi trường {env_name} (khai báo trong config.json)."
        )

    notes_path = folder / "notes.md"
    notes = notes_path.read_text(encoding="utf-8") if notes_path.exists() else ""
    return {"name": config.get("name", folder.name), "dsn": dsn, "notes": notes}


def get_schema_text(dsn: str) -> str:
    """Đọc information_schema qua run_sql, trả về đoạn text mô tả bảng và cột."""
    _, rows = run_sql(dsn, SCHEMA_SQL, max_rows=MAX_COLUMNS)
    if len(rows) >= MAX_COLUMNS:
        raise RuntimeError(f"Schema có từ {MAX_COLUMNS} cột trở lên, có thể đã bị cắt bớt.")

    tables: dict[str, list[str]] = {}
    for table, column, data_type, _ in sorted(rows, key=lambda r: (r[0], r[3])):
        tables.setdefault(table, []).append(f"{column} {data_type}")

    return "\n".join(f"{table}({', '.join(cols)})" for table, cols in tables.items())


def build_context(dataset_dir: str) -> str:
    """Gọi 2 hàm trên, ghép thành đoạn text hoàn chỉnh để đưa vào tin nhắn system."""
    ds = load_dataset(dataset_dir)
    schema = get_schema_text(ds["dsn"])
    return (
        f"## Database: {ds['name']} (PostgreSQL)\n\n"
        f"### Bảng và cột\n{schema}\n\n"
        f"### Ghi chú nghiệp vụ\n{ds['notes'].strip()}\n"
    )
