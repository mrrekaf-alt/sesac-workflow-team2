# 현재 팀 그래프 없이 실행 가능한 시연용 이미지
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY bot.py schema.py ./
USER 10001:10001
ENTRYPOINT ["/app/.venv/bin/python", "bot.py"]
CMD ["--backend", "mock"]
