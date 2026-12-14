"""Giao diện web của trợ lý dữ liệu (Bước 7).

Chạy từ thư mục gốc:  streamlit run assistant/app.py
File này chỉ lo HIỂN THỊ. Toàn bộ xử lý (sinh SQL, chạy, tự sửa, giải thích) nằm trong pipeline.ask().
"""
import json
import logging
import os
import sys
import threading
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

# Streamlit chạy file này như một script, nên thư mục gốc chưa có trong sys.path.
# Thêm vào để "from assistant.xxx import ..." hoạt động giống như khi chạy python -m.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from assistant.pipeline import ask, get_mode  # noqa: E402
from assistant.schema_context import build_context, load_dataset  # noqa: E402

st.set_page_config(page_title="Trợ lý dữ liệu", page_icon="📊", layout="wide")

# Cấu hình: trên máy lấy từ .env, trên Streamlit Cloud lấy từ mục Secrets.
load_dotenv(ROOT / ".env")
try:
    for key, value in st.secrets.items():
        if isinstance(value, (str, int, float, bool)):
            os.environ.setdefault(key, str(value))
except Exception:  # chạy trên máy, không có file secrets: bỏ qua
    pass

DATASETS_DIR = ROOT / "assistant" / "datasets"
MAX_CHART_ROWS = 50
EXAMPLE_COUNT = 4

# Rào chắn chi phí cho bản demo công khai (Bước 8).
MAX_QUESTION_CHARS = 300
SESSION_LIMIT = int(os.environ.get("MAX_QUESTIONS_PER_SESSION", "10"))
DAILY_LIMIT = int(os.environ.get("MAX_QUESTIONS_PER_DAY", "100"))

log = logging.getLogger("assistant.app")


@st.cache_resource
def _daily_counter() -> dict:
    """Bộ đếm DÙNG CHUNG cho mọi người dùng (cache_resource = một đối tượng cho cả app, không theo phiên).
    Mất khi app khởi động lại, nhưng đủ để chặn bị spam trong ngày."""
    return {"date": None, "count": 0, "lock": threading.Lock()}


def take_daily_quota() -> bool:
    """Trừ 1 lượt của hạn mức ngày. Hết hạn mức thì trả về False."""
    counter = _daily_counter()
    with counter["lock"]:  # nhiều người hỏi cùng lúc: khoá để đếm không bị sai
        today = date.today().isoformat()
        if counter["date"] != today:
            counter["date"], counter["count"] = today, 0
        if counter["count"] >= DAILY_LIMIT:
            return False
        counter["count"] += 1
        return True


# ---------- Dữ liệu của dataset (có cache) ----------

def list_datasets() -> list[str]:
    return sorted(p.name for p in DATASETS_DIR.iterdir() if (p / "config.json").exists())


@st.cache_data(ttl=3600, show_spinner="Đang đọc cấu trúc database...")
def get_dataset(name: str) -> dict:
    """Đọc config + schema một lần cho mỗi dataset, giữ trong 1 giờ (không query information_schema mỗi câu hỏi)."""
    folder = DATASETS_DIR / name
    ds = load_dataset(folder)
    questions_file = folder / "questions.json"
    examples = []
    if questions_file.exists():
        examples = [q["question"] for q in json.loads(questions_file.read_text(encoding="utf-8"))]
    return {"title": ds["name"], "dsn": ds["dsn"], "context": build_context(folder), "examples": examples}


# ---------- Định dạng số và bảng ----------

def vn_number(x) -> str:
    """4086120000 -> '4.086.120.000';  53.846 -> '53,85' (kiểu Việt Nam)."""
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return ""
    x = float(x)
    text = f"{x:,.0f}" if x.is_integer() else f"{x:,.2f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def to_dataframe(columns: list[str], rows: list[tuple]) -> pd.DataFrame:
    """Decimal -> float (để vẽ biểu đồ), cột toàn ngày tháng -> kiểu datetime của pandas."""
    clean = [[float(v) if isinstance(v, Decimal) else v for v in row] for row in rows]
    df = pd.DataFrame(clean, columns=columns)
    for col in df.columns:
        values = df[col].dropna()
        if len(values) and values.map(lambda v: isinstance(v, (date, datetime))).all():
            df[col] = pd.to_datetime(df[col])
    return df


def show_table(df: pd.DataFrame) -> None:
    numeric = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
    st.dataframe(df.style.format({c: vn_number for c in numeric}), width="stretch", hide_index=True)


def show_chart(df: pd.DataFrame) -> None:
    """Tự chọn biểu đồ: cột đầu là thời gian -> đường; cột đầu là nhãn -> cột. Không hợp thì không vẽ."""
    if len(df) < 2 or len(df) > MAX_CHART_ROWS or df.shape[1] < 2:
        return
    x = df.columns[0]
    numeric = [c for c in df.columns[1:] if pd.api.types.is_numeric_dtype(df[c])]
    if not numeric:
        return
    y = numeric[0]
    if pd.api.types.is_datetime64_any_dtype(df[x]):
        st.line_chart(df, x=x, y=y)
    else:
        chart = alt.Chart(df).mark_bar().encode(
            x=alt.X(f"{x}:N", sort=None, title=x),  # sort=None: giữ đúng thứ tự dòng của câu SQL
            y=alt.Y(f"{y}:Q", title=y),
            tooltip=[x, y],
        )
        st.altair_chart(chart, width="stretch")


# ---------- Hiển thị một câu trả lời ----------

def show_answer(ans) -> None:
    if ans.cannot_answer:
        st.warning("Câu hỏi này không trả lời được bằng dữ liệu hiện có.")
        return
    if ans.error:
        st.error(f"Chưa trả lời được: câu SQL vẫn lỗi sau {len(ans.attempts)} lần thử.")
    else:
        if ans.explanation:
            st.markdown(ans.explanation)
        df = to_dataframe(ans.columns, ans.rows)
        if df.shape == (1, 1):
            st.metric(label=df.columns[0], value=vn_number(df.iat[0, 0]) if pd.api.types.is_numeric_dtype(df.iloc[:, 0]) else str(df.iat[0, 0]))
        elif df.empty:
            st.info("Câu SQL chạy được nhưng không có dòng nào.")
        else:
            show_chart(df)
            show_table(df)
            if len(ans.rows) >= 500:
                st.caption("Chỉ hiển thị tối đa 500 dòng.")

    # SQL để ở mục thu gọn: người dùng nghiệp vụ không cần xem, người kiểm tra thì bấm mở.
    with st.expander(f"Xem câu SQL · {len(ans.attempts)} lần chạy · {ans.llm_calls} lần gọi LLM · ≈ ${ans.cost:.5f}"):
        for i, attempt in enumerate(ans.attempts, 1):
            if len(ans.attempts) > 1:
                st.caption(f"Lần {i}")
            st.code(attempt["sql"], language="sql")
            if attempt["error"]:
                st.caption(f"Lỗi: {attempt['error']}")


# ---------- Giao diện ----------

if "history" not in st.session_state:
    st.session_state.history = []  # mỗi phần tử: {"dataset", "question", "answer"}
if "pending" not in st.session_state:
    st.session_state.pending = None
if "asked" not in st.session_state:
    st.session_state.asked = 0  # đếm riêng, KHÔNG reset khi bấm "Xoá lịch sử" (tránh lách giới hạn)

with st.sidebar:
    st.header("📊 Trợ lý dữ liệu")
    datasets = list_datasets()
    dataset_name = st.selectbox("Bộ dữ liệu", datasets)
    try:
        dataset = get_dataset(dataset_name)
    except Exception:
        log.exception("Không tải được dataset %s", dataset_name)
        st.error(f"Không tải được bộ dữ liệu '{dataset_name}'. Bạn thử lại sau ít phút nhé.")
        st.stop()

    st.caption(f"{dataset['title']} · chế độ: {get_mode()}")
    total_cost = sum(h["answer"].cost for h in st.session_state.history)
    st.caption(f"Đã hỏi {len(st.session_state.history)} câu · chi phí ≈ ${total_cost:.4f}")
    st.caption(f"Còn {max(SESSION_LIMIT - st.session_state.asked, 0)}/{SESSION_LIMIT} câu hỏi trong phiên này (bản demo).")

    if dataset["examples"]:
        st.subheader("Gợi ý câu hỏi")
        for i, example in enumerate(dataset["examples"][:EXAMPLE_COUNT]):
            if st.button(example, key=f"example_{i}", width="stretch"):
                st.session_state.pending = example

    if st.button("Xoá lịch sử", width="stretch"):
        st.session_state.history = []
        st.rerun()

st.title(dataset["title"])
st.caption("Hỏi bằng tiếng Việt, trợ lý sẽ viết câu SQL, chạy trên database (chỉ đọc) và trả lời.")

# Hiện lại các câu đã hỏi (Streamlit chạy lại toàn bộ file sau mỗi lần tương tác).
for item in st.session_state.history:
    with st.chat_message("user"):
        st.markdown(item["question"])
    with st.chat_message("assistant"):
        show_answer(item["answer"])

question = st.chat_input("Ví dụ: Doanh thu theo từng kênh bán") or st.session_state.pending
st.session_state.pending = None

if question:
    question = question.strip()
    # Kiểm tra theo thứ tự: rẻ trước (độ dài, giới hạn phiên), rồi mới trừ hạn mức chung của cả app.
    if len(question) > MAX_QUESTION_CHARS:
        st.warning(f"Câu hỏi dài quá {MAX_QUESTION_CHARS} ký tự, bạn hỏi ngắn gọn hơn nhé.")
        st.stop()
    if st.session_state.asked >= SESSION_LIMIT:
        st.warning(f"Bản demo giới hạn {SESSION_LIMIT} câu hỏi mỗi phiên. Cảm ơn bạn đã dùng thử!")
        st.stop()
    if not take_daily_quota():
        st.warning("Bản demo đã hết lượt hỏi của hôm nay. Bạn quay lại vào ngày mai nhé!")
        st.stop()
    st.session_state.asked += 1

    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Đang phân tích..."):
            try:
                ans = ask(question, dataset["dsn"], dataset["context"])
            except Exception:
                # Chi tiết lỗi chỉ ghi vào log (xem được trong Manage app trên Streamlit Cloud),
                # người dùng chỉ thấy thông báo chung: không lộ tên máy chủ, cấu hình...
                log.exception("Lỗi khi xử lý câu hỏi: %s", question)
                st.error("Có lỗi khi xử lý câu hỏi. Bạn thử lại sau ít phút nhé.")
                st.stop()
        show_answer(ans)
    st.session_state.history.append({"dataset": dataset_name, "question": question, "answer": ans})
