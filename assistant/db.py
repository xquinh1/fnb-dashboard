import psycopg2

ALLOWED_STARTS = ("select", "with")


def validate_sql(sql: str) -> str:
    """Làm sạch và kiểm tra câu SQL. Hợp lệ -> trả về câu đã làm sạch, không hợp lệ -> ValueError."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise ValueError("Câu SQL rỗng.")
    if not cleaned.lower().startswith(ALLOWED_STARTS):
        raise ValueError("Chỉ cho phép câu SELECT hoặc WITH.")
    if ";" in cleaned:
        raise ValueError("Chỉ cho phép MỘT câu lệnh, không được có dấu ';' ở giữa.")
    return cleaned


def run_sql(dsn: str, sql: str, max_rows: int = 500, timeout_ms: int = 5000):
    """Chạy câu SELECT an toàn. Trả về (columns, rows)."""
    cleaned = validate_sql(sql)
    wrapped = f"SELECT * FROM (\n{cleaned}\n) AS t LIMIT {int(max_rows)}"

    conn = psycopg2.connect(dsn)
    try:
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = %s", (int(timeout_ms),))
            cur.execute(wrapped)
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
        return columns, rows
    finally:
        conn.close()