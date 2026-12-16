FROM node:24-bookworm-slim AS web
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 WH_DB=/app/data/writing.db
COPY pyproject.toml .
COPY src/ src/
RUN pip install --no-cache-dir '.[web]' && useradd --uid 10001 --create-home writer && mkdir data && chown writer data
COPY backend/ backend/
COPY --from=web /frontend/dist frontend/dist
USER writer
EXPOSE 8080
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/api/v1/health/ready',timeout=3)"
CMD ["python","-m","uvicorn","backend.app:app","--host","0.0.0.0","--port","8080","--workers","1","--no-access-log","--no-proxy-headers"]
