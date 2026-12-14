"""Giao diện web của trợ lý dữ liệu (Bước 7).

Chạy từ thư mục gốc:  streamlit run assistant/app.py
File này chỉ lo HIỂN THỊ. Toàn bộ xử lý (sinh SQL, chạy, tự sửa, giải thích) nằm trong pipeline.ask().
"""
import json
import sys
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

load_dotenv(ROOT / ".env")
DATASETS_DIR = ROOT / "assistant" / "datasets"
MAX_CHART_ROWS = 50
EXAMPLE_COUNT = 4

st.set_page_config(page_title="Trợ lý dữ liệu", page_icon="📊", layout="wide")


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

with st.sidebar:
    st.header("📊 Trợ lý dữ liệu")
    datasets = list_datasets()
    dataset_name = st.selectbox("Bộ dữ liệu", datasets)
    try:
        dataset = get_dataset(dataset_name)
    except Exception as e:
        st.error(f"Không tải được dataset '{dataset_name}': {e}")
        st.stop()

    st.caption(f"{dataset['title']} · chế độ: {get_mode()}")
    total_cost = sum(h["answer"].cost for h in st.session_state.history)
    st.caption(f"Đã hỏi {len(st.session_state.history)} câu · chi phí ≈ ${total_cost:.4f}")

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
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Đang phân tích..."):
            try:
                ans = ask(question, dataset["dsn"], dataset["context"])
            except Exception as e:
                st.error(f"Có lỗi khi xử lý câu hỏi: {type(e).__name__}: {e}")
                st.stop()
        show_answer(ans)
    st.session_state.history.append({"dataset": dataset_name, "question": question, "answer": ans})
