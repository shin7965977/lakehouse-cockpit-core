FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY requirements-erp-copilot.txt ./
RUN pip install --no-cache-dir -r requirements-erp-copilot.txt

COPY api/ ./api/
COPY services/ ./services/

EXPOSE 8080
CMD ["sh", "-c", "uvicorn api.erp_copilot:app --host 0.0.0.0 --port ${PORT:-8080}"]
