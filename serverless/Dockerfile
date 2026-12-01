FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m -u 10001 appuser && chown -R appuser:appuser /app
LABEL org.opencontainers.image.source="https://github.com/joyce0101/safe_cell"
LABEL org.opencontainers.image.description="Safe Cell serverless worker (mock MDP + MCP + passkey + audit)"
LABEL org.opencontainers.image.licenses="MIT"

USER appuser
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1
CMD ["uvicorn", "worker:app", "--host", "0.0.0.0", "--port", "8000"]
