FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps chromium
COPY . .
ENV DATABASE_PATH=/data/crm.sqlite3
VOLUME ["/data"]
EXPOSE 8000
# One worker process (with threads) keeps the SQLite database and the built-in scheduler simple.
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--timeout", "120", "--bind", "0.0.0.0:8000", "wsgi:app"]
