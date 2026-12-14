"""Chế độ agent (Bước 6): LLM tự gọi công cụ get_schema và run_sql (function calling),
tự kiểm tra dữ liệu, tự sửa khi SQL lỗi, rồi trả lời 1-2 câu giải thích.

Khác với pipeline.py: ở đây LLM quyết định gọi công cụ nào và bao nhiêu lần,
code chỉ thực thi công cụ và giới hạn số lượt.
"""
import json
import os

from openai import OpenAI

from assistant.db import run_sql
from assistant.llm import NO_ANSWER, SQL_RULES, estimate_cost
from assistant.pipeline import MAX_ERROR_CHARS, RETRYABLE_ERRORS, Answer

# Kết quả run_sql gửi lại cho LLM tối đa ngần này dòng (tiết kiệm token).
# Bảng đầy đủ (tối đa 500 dòng) vẫn được giữ trong Answer để hiển thị cho người dùng.
ROWS_FOR_LLM = 30

AGENT_RULES = f"""Bạn là chuyên viên phân tích dữ liệu. Bạn trả lời câu hỏi tiếng Việt bằng cách truy vấn database PostgreSQL qua các công cụ.

Cách làm:
1. Gọi get_schema để biết bảng, cột và ghi chú nghiệp vụ (gọi một lần là đủ).
2. Nếu chưa chắc giá trị trong một cột (ví dụ tên chi nhánh, thành phố, nhóm món), dùng run_sql với SELECT DISTINCT để kiểm tra trước.
3. Lần gọi run_sql CUỐI CÙNG phải là câu SQL trả lời câu hỏi. Nếu bị lỗi, đọc thông báo lỗi và gọi lại với câu đã sửa.
4. Khi đã có kết quả, trả lời bằng 1-2 câu tiếng Việt nêu con số hoặc ý chính. Không lặp lại cả bảng, không viết lại câu SQL.

Quy tắc viết SQL:
{SQL_RULES}

Nếu câu hỏi không thể trả lời bằng dữ liệu này: không gọi run_sql, chỉ trả lời đúng một từ: {NO_ANSWER}
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_schema",
            "description": "Lấy danh sách bảng, cột và ghi chú nghiệp vụ của database. Gọi trước khi viết SQL.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": (
                "Chạy MỘT câu SELECT hoặc WITH trên PostgreSQL (chỉ đọc, giới hạn số dòng và thời gian). "
                "Dùng để kiểm tra dữ liệu (ví dụ SELECT DISTINCT) hoặc chạy câu trả lời cuối cùng."
            ),
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string", "description": "Câu SQL SELECT hoặc WITH."}},
                "required": ["sql"],
                "additionalProperties": False,
            },
        },
    },
]


def default_max_steps() -> int:
    """Số lượt gọi LLM tối đa cho một câu hỏi, đọc từ MAX_AGENT_STEPS (mặc định 6). Chống vòng lặp vô hạn."""
    return int(os.environ.get("MAX_AGENT_STEPS", "6"))


def _rows_for_llm(columns: list[str], rows: list[tuple]) -> str:
    """Đóng gói kết quả thành JSON ngắn gọn cho LLM. Decimal, datetime... được đổi sang chuỗi."""
    payload = {
        "columns": columns,
        "row_count": len(rows),
        "rows": [list(r) for r in rows[:ROWS_FOR_LLM]],
        "truncated": len(rows) > ROWS_FOR_LLM,
    }
    return json.dumps(payload, ensure_ascii=False, default=str)


def _run_sql_tool(args: dict, dsn: str, result: Answer) -> str:
    """Thực thi công cụ run_sql. Lần gọi cuối cùng quyết định kết quả của câu hỏi."""
    sql = str(args.get("sql", "")).strip()
    result.sql = sql
    try:
        result.columns, result.rows = run_sql(dsn, sql)
    except RETRYABLE_ERRORS as e:
        error = f"{type(e).__name__}: {str(e).strip()}"[:MAX_ERROR_CHARS]
        result.columns, result.rows, result.error = [], [], error
        result.attempts.append({"sql": sql, "error": error})
        return f"ERROR: {error}"
    result.error = None
    result.attempts.append({"sql": sql, "error": None})
    return _rows_for_llm(result.columns, result.rows)


def answer_agent(question: str, dsn: str, context: str, max_steps: int | None = None) -> Answer:
    if max_steps is None:
        max_steps = default_max_steps()
    model = os.environ["LLM_MODEL"]
    client = OpenAI()
    result = Answer(question=question)
    messages = [
        {"role": "system", "content": AGENT_RULES},
        {"role": "user", "content": question},
    ]

    for _ in range(max_steps):
        response = client.chat.completions.create(model=model, messages=messages, tools=TOOLS)
        result.llm_calls += 1
        result.input_tokens += response.usage.prompt_tokens
        result.output_tokens += response.usage.completion_tokens
        result.cost += estimate_cost(model, response.usage) or 0.0
        message = response.choices[0].message

        # Không gọi công cụ nữa -> LLM đã trả lời xong.
        if not message.tool_calls:
            text = (message.content or "").strip()
            if not result.attempts and NO_ANSWER in text:
                result.cannot_answer = True
            elif not result.attempts:
                result.error = "LLM kết thúc mà không chạy câu SQL nào."
            else:
                result.explanation = text
            return result

        # Ghi lại yêu cầu gọi công cụ của LLM, rồi thực thi từng công cụ và gửi kết quả về.
        messages.append({
            "role": "assistant",
            "content": message.content,
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in message.tool_calls
            ],
        })
        for tc in message.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                output = "ERROR: tham số không phải JSON hợp lệ."
            else:
                if tc.function.name == "get_schema":
                    output = context
                elif tc.function.name == "run_sql":
                    output = _run_sql_tool(args, dsn, result)
                else:
                    output = f"ERROR: không có công cụ tên {tc.function.name}."
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": output})

    result.error = f"Dừng vì vượt quá {max_steps} lượt gọi LLM mà chưa trả lời xong."
    return result
