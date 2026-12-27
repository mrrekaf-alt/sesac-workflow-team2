FROM node:22-alpine AS activity-build
WORKDIR /activity
COPY activity/package.json activity/package-lock.json ./
RUN npm ci
COPY activity/index.html ./
COPY activity/src ./src
COPY activity/public ./public
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY bot.py schema.py graph.py tools.py db.py rag.py prompts.py followups.py activity_server.py refresh.py ingest.py policy_schema.py railway_start.py ./
COPY prompts ./prompts
COPY --from=activity-build /activity/dist ./activity/dist
RUN mkdir -p /app/outputs && chown 10001:10001 /app/outputs
USER 10001:10001
ENV ACTIVITY_HOST=0.0.0.0
EXPOSE 8765
CMD ["/app/.venv/bin/python", "-u", "railway_start.py"]
