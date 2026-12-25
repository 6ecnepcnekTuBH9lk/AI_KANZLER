FROM node:24-bookworm-slim AS frontend-build
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src/ ./src/
COPY frontend/public/ ./public/
RUN npm run build

FROM python:3.12-slim-bookworm AS python-dependencies
WORKDIR /build
COPY requirements.runtime.lock.txt ./
RUN python -m venv /opt/kanzler \
    && /opt/kanzler/bin/python -m pip install --no-cache-dir -r requirements.runtime.lock.txt \
    && /opt/kanzler/bin/python -m pip check

FROM python:3.12-slim-bookworm AS runtime
ENV PATH="/opt/kanzler/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KANZLER_DATA_DIR=/data
WORKDIR /app
LABEL ai.kanzler.application="platform"
RUN groupadd --gid 10001 kanzler \
    && useradd --uid 10001 --gid kanzler --no-create-home kanzler \
    && install -d -o kanzler -g kanzler /data /exchange
COPY --from=python-dependencies /opt/kanzler /opt/kanzler
# Exact sealed inputs only. Keep the same kit for export without Git or host mounts.
COPY . .
COPY --from=frontend-build /build/dist/ ./frontend/dist/
USER kanzler
RUN python scripts/package_release.py --check
RUN PYTHONPATH=/app/backend python -c "import dotenv, docx, openpyxl, smbclient, smbprotocol; from app.main import app"
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
