"""Chạy bộ kiểm thử: hỏi LLM từng câu, chạy SQL của LLM và gold SQL, so KẾT QUẢ (không so câu SQL).

Cách dùng (từ thư mục gốc):
    python -m assistant.eval.run_eval            # chạy tất cả câu hỏi
    python -m assistant.eval.run_eval 3 14       # chỉ chạy câu 3 và 14
Đổi dataset: $env:DATASET = "ten_thu_muc"  (mặc định: fnb)
Chọn chế độ: $env:ASSISTANT_MODE = "agent"  (mặc định: pipeline; ở chế độ pipeline không gọi phần giải thích)
Tắt tự sửa lỗi ở chế độ pipeline: $env:MAX_RETRIES = "0"  (mặc định: 2)
"""
import itertools
import json
import os
import sys
import time
from datetime import date, datetime
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from assistant.db import run_sql
from assistant.pipeline import ask, default_max_retries, get_mode
from assistant.schema_context import build_context, load_dataset

DATASETS_DIR = Path(__file__).resolve().parent.parent / "datasets"
RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Hai số được coi là bằng nhau nếu chênh lệch <= ABS_TOL (chấp nhận làm tròn 1 chữ số thập phân)
# hoặc <= REL_TOL tính theo tỷ lệ (chấp nhận làm tròn số lớn, ví dụ 162924.59 -> 162925).
ABS_TOL = 0.051
REL_TOL = 1e-4


# ---------- So sánh kết quả (cách chấm linh hoạt) ----------

def _norm(v):
    """Đưa giá trị về dạng chung để so sánh: số -> float, ngày -> chuỗi ISO, chữ -> chữ thường."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == dtime(0) else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v).strip().casefold()


def _equal(a, b) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        diff = abs(a - b)
        return diff <= ABS_TOL or diff <= REL_TOL * max(abs(a), abs(b))
    return a == b


def _sort_key(row):
    return [(0, 0) if v is None else (1, v) if isinstance(v, float) else (2, str(v)) for v in row]


def _rows_match(gold_rows, pred_rows, ordered: bool) -> bool:
    if len(gold_rows) != len(pred_rows):
        return False
    if not ordered:
        gold_rows = sorted(gold_rows, key=_sort_key)
        pred_rows = sorted(pred_rows, key=_sort_key)
    return all(
        all(_equal(g, p) for g, p in zip(g_row, p_row))
        for g_row, p_row in zip(gold_rows, pred_rows)
    )


def compare_results(gold_cols, gold_rows, pred_cols, pred_rows, ordered: bool) -> tuple[bool, str]:
    """Đúng khi: cùng số dòng, và MỖI cột của gold tìm được một cột của LLM có cùng giá trị
    (bỏ qua tên cột, LLM được phép có thêm cột), giá trị khớp theo từng dòng.
    ordered=True thì thứ tự dòng cũng phải khớp."""
    if len(gold_rows) != len(pred_rows):
        return False, f"số dòng khác nhau: gold {len(gold_rows)}, LLM {len(pred_rows)}"

    g = [[_norm(v) for v in row] for row in gold_rows]
    p = [[_norm(v) for v in row] for row in pred_rows]

    # Bước 1: với mỗi cột gold, tìm các cột LLM có cùng tập giá trị (chưa xét ghép dòng).
    candidates = []
    for gi, name in enumerate(gold_cols):
        gold_col = [(row[gi],) for row in g]
        matches = [
            pj for pj in range(len(pred_cols))
            if _rows_match(gold_col, [(row[pj],) for row in p], ordered=False)
        ]
        if not matches:
            return False, f"không có cột nào của LLM khớp với cột gold '{name}'"
        candidates.append(matches)

    # Bước 2: thử các cách ghép cột, kiểm tra giá trị khớp theo từng dòng.
    for mapping in itertools.product(*candidates):
        if len(set(mapping)) < len(mapping):
            continue
        projected = [[row[pj] for pj in mapping] for row in p]
        if _rows_match(g, projected, ordered):
            return True, "khớp"

    if ordered:
        return False, "giá trị từng cột khớp nhưng sai thứ tự dòng hoặc ghép dòng sai"
    return False, "giá trị từng cột khớp nhưng ghép theo dòng không khớp"


# ---------- Chạy một câu hỏi ----------

def evaluate_one(q: dict, dsn: str, context: str) -> dict:
    result = {
        "id": q["id"], "level": q.get("level", ""), "question": q["question"],
        "gold_sql": q["gold_sql"], "pred_sql": None, "passed": False, "reason": "",
        "attempts": [], "first_try_error": False, "explanation": None, "llm_calls": 0,
        "input_tokens": 0, "output_tokens": 0, "cost": 0.0,
    }

    # Gold SQL lỗi nghĩa là bộ test sai -> dừng hẳn để sửa, không tính vào tỷ lệ.
    gold_cols, gold_rows = run_sql(dsn, q["gold_sql"])

    try:
        ans = ask(q["question"], dsn, context, explain=False)
    except Exception as e:
        result["reason"] = f"lỗi gọi LLM hoặc mất kết nối: {type(e).__name__}: {e}"
        return result

    result.update(
        pred_sql=ans.sql, attempts=ans.attempts,
        first_try_error=bool(ans.attempts and ans.attempts[0]["error"]),
        explanation=ans.explanation, llm_calls=ans.llm_calls,
        input_tokens=ans.input_tokens, output_tokens=ans.output_tokens, cost=ans.cost,
    )

    if ans.cannot_answer:
        result["reason"] = "LLM trả lời CANNOT_ANSWER"
        return result
    if ans.error:
        result["reason"] = f"SQL vẫn lỗi sau {len(ans.attempts)} lần thử: {ans.error}"
        return result

    result["passed"], result["reason"] = compare_results(
        gold_cols, gold_rows, ans.columns, ans.rows, ordered=q.get("order_matters", False)
    )
    return result


# ---------- Chương trình chính ----------

def main() -> None:
    load_dotenv()
    dataset_name = os.environ.get("DATASET", "fnb")
    dataset_dir = DATASETS_DIR / dataset_name
    model = os.environ["LLM_MODEL"]
    mode = get_mode()
    max_retries = default_max_retries()
    run_label = f"{mode}_r{max_retries}" if mode == "pipeline" else mode

    dsn = load_dataset(dataset_dir)["dsn"]
    context = build_context(dataset_dir)
    questions = json.loads((dataset_dir / "questions.json").read_text(encoding="utf-8"))

    wanted = {int(a) for a in sys.argv[1:]}
    if wanted:
        questions = [q for q in questions if q["id"] in wanted]

    print(f"Dataset: {dataset_name} | Model: {model} | Chế độ: {run_label} | Số câu: {len(questions)}\n")
    start = time.time()
    results = []
    for q in questions:
        r = evaluate_one(q, dsn, context)
        results.append(r)
        mark = "ĐÚNG" if r["passed"] else "SAI "
        retry_note = f" ({len(r['attempts'])} câu SQL, {r['llm_calls']} lần gọi LLM)" if len(r["attempts"]) > 1 else ""
        print(f"[{mark}] #{r['id']:>2} ({r['level']}) {r['question']}{retry_note}")
        if r["first_try_error"]:
            print(f"         lỗi lần đầu: {r['attempts'][0]['error'][:150]}")
        if not r["passed"]:
            print(f"         lý do: {r['reason']}")
            print(f"         SQL cuối của LLM: {r['pred_sql']}")

    # Tổng kết
    total = len(results)
    passed = sum(r["passed"] for r in results)
    cost = sum(r["cost"] for r in results)
    elapsed = time.time() - start

    print("\n========== TỔNG KẾT ==========")
    print(f"Tỷ lệ đúng: {passed}/{total} = {passed / total:.0%}" if total else "Không có câu hỏi nào.")
    by_level: dict[str, list[bool]] = {}
    for r in results:
        by_level.setdefault(r["level"], []).append(r["passed"])
    for level, marks in by_level.items():
        print(f"  {level:<12} {sum(marks)}/{len(marks)}")
    first_errors = sum(r["first_try_error"] for r in results)
    fixed = sum(r["first_try_error"] and r["passed"] for r in results)
    print(f"SQL lỗi ở lần đầu: {first_errors} câu | tự sửa xong và chấm ĐÚNG: {fixed} câu")
    print(f"Chi phí: ${cost:.4f} (trung bình ${cost / max(total, 1):.6f}/câu) | Thời gian: {elapsed:.0f} giây")

    # Lưu kết quả để so sánh giữa các lần chạy (Bước 5: trước/sau khi thêm tự sửa lỗi)
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RESULTS_DIR / f"{stamp}_{dataset_name}_{model}_{run_label}.json"
    summary = {
        "dataset": dataset_name, "model": model, "mode": mode,
        "max_retries": max_retries if mode == "pipeline" else None,
        "total": total, "passed": passed, "accuracy": passed / total if total else None,
        "first_try_errors": first_errors, "fixed_by_retry": fixed,
        "cost_usd": cost, "elapsed_s": round(elapsed, 1), "results": results,
    }
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Đã lưu chi tiết: {out}")


if __name__ == "__main__":
    main()
