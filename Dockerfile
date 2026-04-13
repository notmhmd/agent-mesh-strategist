# uv for fast, deterministic dependency installs (https://github.com/astral-sh/uv)
FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY requirements.txt .
RUN uv pip install --system -r requirements.txt
COPY src ./src
ENV PYTHONPATH=/app/src
ENV STRATEGIST_INTERVAL_SEC=120
CMD ["python", "-m", "strategist.main"]
