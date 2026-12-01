FROM node:24-bookworm-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src/ ./src/
COPY frontend/public/licenses/ ./public/licenses/
RUN npm run build

FROM python:3.12-slim-bookworm AS app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY backend/requirements.lock.txt ./backend/requirements.lock.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r backend/requirements.lock.txt \
    && groupadd --gid 10001 rdp \
    && useradd --uid 10001 --gid 10001 --no-create-home rdp
COPY backend/app/ ./backend/app/
COPY --from=frontend /build/frontend/dist ./frontend/dist
COPY docker/run.py ./docker/run.py
USER 10001:10001
ENTRYPOINT ["python", "/app/docker/run.py"]
CMD ["python", "-m", "uvicorn", "backend.app.main:app", "--host", "127.0.0.1", "--port", "8000", "--forwarded-allow-ips", "127.0.0.1", "--no-access-log"]

FROM app AS speech
USER root
COPY backend/requirements-speech.txt ./backend/requirements-speech.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r backend/requirements-speech.txt
USER 10001:10001

FROM app AS runtime
