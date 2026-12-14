"""Luồng chính, dùng chung cho CLI, bộ kiểm thử và giao diện web:
câu hỏi -> LLM sinh SQL -> chạy -> nếu lỗi thì gửi lỗi cho LLM tự sửa (tối đa max_retries lần).
"""
import os
from dataclasses import dataclass, field

import psycopg2
import psycopg2.errors

from assistant.db import run_sql
from assistant.llm import NO_ANSWER, build_messages, complete_sql, estimate_cost, explain_result, fix_message

# Lỗi mà LLM có thể sửa được bằng cách viết lại câu SQL:
# - ValueError: validate_sql chặn (không phải SELECT, nhiều câu lệnh...)
# - ProgrammingError: sai cú pháp, sai tên bảng/cột, thiếu quyền
# - DataError: chia cho 0, sai kiểu dữ liệu...
# - QueryCanceled: chạy quá statement_timeout
# Lỗi mất kết nối (OperationalError khác) KHÔNG nằm ở đây: LLM không sửa được, nên báo lỗi ngay.
RETRYABLE_ERRORS = (ValueError, psycopg2.ProgrammingError, psycopg2.DataError, psycopg2.errors.QueryCanceled)

# Chỉ gửi tối đa ngần này ký tự của thông báo lỗi cho LLM (tiết kiệm token, tránh lộ thông tin thừa).
MAX_ERROR_CHARS = 500


def default_max_retries() -> int:
    """Số lần tự sửa tối đa, đọc từ biến môi trường MAX_RETRIES (mặc định 2). Đặt 0 để tắt tự sửa."""
    return int(os.environ.get("MAX_RETRIES", "2"))


@dataclass
class Answer:
    question: str
    sql: str | None = None                            # câu SQL cuối cùng
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    error: str | None = None                          # lỗi của lần thử cuối (None nếu chạy được)
    cannot_answer: bool = False                       # LLM trả lời CANNOT_ANSWER
    attempts: list[dict] = field(default_factory=list)  # mỗi lần thử: {"sql": ..., "error": ...}
    explanation: str | None = None                    # 1-2 câu giải thích (chỉ chế độ agent)
    llm_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0

    @property
    def ok(self) -> bool:
        return self.error is None and not self.cannot_answer


def answer(question: str, dsn: str, context: str, max_retries: int | None = None,
           explain: bool = False) -> Answer:
    """explain=True: sau khi chạy được SQL, gọi LLM thêm 1 lần để viết 1-2 câu giải thích."""
    if max_retries is None:
        max_retries = default_max_retries()
    model = os.environ["LLM_MODEL"]
    result = Answer(question=question)
    messages = build_messages(question, context)

    for _ in range(max_retries + 1):
        sql, usage = complete_sql(messages)
        result.sql = sql
        result.llm_calls += 1
        result.input_tokens += usage.prompt_tokens
        result.output_tokens += usage.completion_tokens
        result.cost += estimate_cost(model, usage) or 0.0

        if sql == NO_ANSWER:
            result.cannot_answer = True
            result.attempts.append({"sql": sql, "error": None})
            return result

        try:
            result.columns, result.rows = run_sql(dsn, sql)
        except RETRYABLE_ERRORS as e:
            error = f"{type(e).__name__}: {str(e).strip()}"[:MAX_ERROR_CHARS]
            result.attempts.append({"sql": sql, "error": error})
            result.error = error
            # Cho LLM thấy câu SQL sai của chính nó và thông báo lỗi, rồi yêu cầu sửa.
            messages = messages + [
                {"role": "assistant", "content": sql},
                {"role": "user", "content": fix_message(error)},
            ]
            continue

        result.attempts.append({"sql": sql, "error": None})
        result.error = None
        if explain:
            _add_explanation(result, model)
        return result

    return result  # hết số lần thử mà vẫn lỗi: result.error giữ lỗi cuối cùng


def _add_explanation(result: Answer, model: str) -> None:
    """Giải thích là phần phụ: nếu lỗi thì bỏ qua, không làm hỏng câu trả lời chính."""
    try:
        text, usage = explain_result(result.question, result.columns, result.rows)
    except Exception:
        return
    result.explanation = text
    result.llm_calls += 1
    result.input_tokens += usage.prompt_tokens
    result.output_tokens += usage.completion_tokens
    result.cost += estimate_cost(model, usage) or 0.0


def get_mode() -> str:
    """Chế độ trả lời, đọc từ ASSISTANT_MODE: 'pipeline' (mặc định) hoặc 'agent' (function calling).
    Mặc định là pipeline vì với gpt-5.4-nano nó đúng hơn (98% so với 95%) và rẻ hơn khoảng 3 lần (xem eval/results)."""
    mode = os.environ.get("ASSISTANT_MODE", "pipeline")
    if mode not in ("agent", "pipeline"):
        raise ValueError(f"ASSISTANT_MODE không hợp lệ: {mode!r} (chỉ nhận 'agent' hoặc 'pipeline').")
    return mode


def ask(question: str, dsn: str, context: str, explain: bool = True) -> Answer:
    """Điểm vào chung cho CLI, bộ kiểm thử và giao diện web: chọn chế độ theo ASSISTANT_MODE.
    explain chỉ áp dụng cho pipeline (agent luôn tự giải thích). Bộ kiểm thử đặt explain=False
    vì chỉ chấm câu SQL, không cần tốn tiền cho phần giải thích."""
    if get_mode() == "agent":
        from assistant.agent import answer_agent  # import ở đây để tránh vòng import (agent.py import pipeline.py)
        return answer_agent(question, dsn, context)
    return answer(question, dsn, context, explain=explain)
