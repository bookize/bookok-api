# Cloud Run 이미지. API 서비스와 작업(90일 삭제, DB 마이그레이션)이 같은 이미지를 쓴다.
#   API:        기본 CMD
#   90일 삭제:  python -m jobs.purge
#   마이그레이션: alembic upgrade head
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY alembic.ini ./
COPY migrations ./migrations
COPY jobs ./jobs
COPY app ./app

# 호출 제한이 프로세스 메모리 기반이라 워커는 1개(#54).
# access log는 쓰지 않는다(Cloud Run 요청 로그가 따로 있고, 앱 로그에 IP를 남기지 않는다).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --no-access-log"]
