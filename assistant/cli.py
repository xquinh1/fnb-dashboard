"""Chạy pipeline v1 bằng dòng lệnh.

Cách dùng (từ thư mục gốc):  python -m assistant.cli "Doanh thu theo từng kênh bán"
Đổi dataset:                  $env:DATASET = "ten_thu_muc"   (mặc định: fnb)
Chọn chế độ:                  $env:ASSISTANT_MODE = "agent"   (mặc định: pipeline)
Tắt tự sửa lỗi (pipeline):    $env:MAX_RETRIES = "0"          (mặc định: 2)
"""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from assistant.pipeline import ask, get_mode
from assistant.schema_context import build_context, load_dataset

DATASETS_DIR = Path(__file__).parent / "datasets"
SHOW_ROWS = 20


def print_table(columns: list[str], rows: list[tuple]) -> None:
    print(" | ".join(columns))
    print("-" * 60)
    for row in rows[:SHOW_ROWS]:
        print(" | ".join(str(v) for v in row))
    if len(rows) > SHOW_ROWS:
        print(f"... (còn {len(rows) - SHOW_ROWS} dòng nữa)")


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit('Cách dùng: python -m assistant.cli "câu hỏi"')
    question = " ".join(sys.argv[1:])

    load_dotenv()
    dataset_dir = DATASETS_DIR / os.environ.get("DATASET", "fnb")
    dsn = load_dataset(dataset_dir)["dsn"]
    context = build_context(dataset_dir)

    result = ask(question, dsn, context)

    print(f"Câu hỏi: {question}   [chế độ: {get_mode()}]\n")
    for i, attempt in enumerate(result.attempts, 1):
        print(f"--- SQL lần {i} ---\n{attempt['sql']}")
        if attempt["error"]:
            print(f">>> Lỗi: {attempt['error']}")
        print()

    print(f"Token: input {result.input_tokens}, output {result.output_tokens}, "
          f"chi phí ≈ ${result.cost:.6f} ({result.llm_calls} lần gọi LLM)\n")

    if result.cannot_answer:
        print("LLM trả lời: không thể trả lời câu hỏi này bằng dữ liệu hiện có.")
        return
    if result.error:
        print(f"Không chạy được sau {len(result.attempts)} lần thử. Lỗi cuối: {result.error}")
        return

    print(f"Kết quả ({len(result.rows)} dòng):")
    print_table(result.columns, result.rows)
    if result.explanation:
        print(f"\nGiải thích: {result.explanation}")


if __name__ == "__main__":
    main()
