"""Gọi LLM để chuyển câu hỏi tiếng Việt thành một câu SQL, và giải thích kết quả."""
import json
import os
import re

from openai import OpenAI

NO_ANSWER = "CANNOT_ANSWER"

# Quy tắc viết SQL, dùng chung cho chế độ pipeline (Bước 3-5) và agent (Bước 6).
SQL_RULES = """- Chỉ viết đúng một câu SELECT (được phép bắt đầu bằng WITH). Không INSERT, UPDATE, DELETE, CREATE, DROP, ALTER.
- Chỉ dùng bảng và cột có trong phần "Bảng và cột". Không bịa tên bảng hay tên cột.
- Tuân theo "Ghi chú nghiệp vụ": công thức, giá trị của các cột phân loại, cách tính thời gian.
- Đặt alias dễ hiểu (tiếng Việt không dấu, snake_case) cho cột tính toán, ví dụ: doanh_thu, so_don.
- Số tiền và tỷ lệ phần trăm: làm tròn bằng ROUND(... , số chữ số) trên kiểu numeric.
- Câu hỏi dạng xếp hạng hoặc danh sách: có ORDER BY phù hợp; "top N" thì có LIMIT N."""

RULES = f"""Bạn là chuyên viên phân tích dữ liệu. Nhiệm vụ: chuyển câu hỏi tiếng Việt thành MỘT câu SQL chạy trên PostgreSQL.

Quy tắc:
{SQL_RULES}
- Chỉ trả về câu SQL. Không giải thích, không bọc trong ```.
- Nếu không thể trả lời câu hỏi bằng dữ liệu này, chỉ trả về đúng một từ: {NO_ANSWER}
"""

# Giá USD cho mỗi 1 triệu token (input, output), theo trang giá OpenAI tháng 12/2026.
PRICES_PER_MILLION = {
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o-mini": (0.15, 0.60),
}

_FENCE = re.compile(r"^```(?:sql)?\s*|\s*```$", re.IGNORECASE)


def clean_sql(text: str) -> str:
    """Gỡ ```sql ... ``` nếu LLM vẫn bọc câu trả lời, và bỏ khoảng trắng thừa."""
    return _FENCE.sub("", text.strip()).strip()


def estimate_cost(model: str, usage) -> float | None:
    """Ước tính chi phí (USD) của một lần gọi. Model không có trong bảng giá thì trả về None."""
    price = PRICES_PER_MILLION.get(model)
    if price is None or usage is None:
        return None
    return (usage.prompt_tokens * price[0] + usage.completion_tokens * price[1]) / 1_000_000


FIX_TEMPLATE = """Câu SQL vừa rồi bị lỗi khi chạy:
{error}

Hãy viết lại MỘT câu SQL đã sửa để trả lời đúng câu hỏi ban đầu.
Nếu lỗi là timeout (statement timeout) thì câu SQL đang chạy quá chậm: hãy viết cách đơn giản hơn.
Chỉ trả về câu SQL."""


def build_messages(question: str, context: str) -> list[dict]:
    """Hội thoại ban đầu: system (luật chơi + context) và user (câu hỏi)."""
    return [
        {"role": "system", "content": RULES + "\n" + context},
        {"role": "user", "content": question},
    ]


def fix_message(error: str) -> str:
    """Tin nhắn gửi lại cho LLM khi câu SQL trước bị lỗi."""
    return FIX_TEMPLATE.format(error=error)


def complete_sql(messages: list[dict]) -> tuple[str, object]:
    """Gửi cả hội thoại cho LLM. Trả về (câu SQL đã làm sạch, usage)."""
    client = OpenAI()
    response = client.chat.completions.create(model=os.environ["LLM_MODEL"], messages=messages)
    sql = clean_sql(response.choices[0].message.content or "")
    return sql, response.usage


def generate_sql(question: str, context: str) -> tuple[str, object]:
    """Sinh SQL một lần, không sửa lỗi."""
    return complete_sql(build_messages(question, context))


EXPLAIN_RULES = """Bạn là chuyên viên phân tích dữ liệu. Dựa vào câu hỏi và kết quả truy vấn được cung cấp,
trả lời bằng 1-2 câu tiếng Việt, nêu con số hoặc ý chính.
- Chỉ dùng số liệu có trong kết quả. Không bịa thêm số, không suy đoán nguyên nhân.
- Viết số tiền dễ đọc kiểu Việt Nam, ví dụ: 4,09 tỷ đồng; 736,6 triệu đồng.
- Không lặp lại cả bảng, không nhắc tới SQL."""

# Chỉ gửi tối đa ngần này dòng kết quả cho LLM khi nhờ giải thích (tiết kiệm token).
EXPLAIN_MAX_ROWS = 20


def explain_result(question: str, columns: list[str], rows: list[tuple]) -> tuple[str, object]:
    """Nhờ LLM viết 1-2 câu giải thích kết quả. Trả về (câu giải thích, usage)."""
    data = json.dumps(
        {"columns": columns, "row_count": len(rows), "rows": [list(r) for r in rows[:EXPLAIN_MAX_ROWS]]},
        ensure_ascii=False, default=str,
    )
    client = OpenAI()
    response = client.chat.completions.create(
        model=os.environ["LLM_MODEL"],
        messages=[
            {"role": "system", "content": EXPLAIN_RULES},
            {"role": "user", "content": f"Câu hỏi: {question}\n\nKết quả:\n{data}"},
        ],
    )
    return (response.choices[0].message.content or "").strip(), response.usage
