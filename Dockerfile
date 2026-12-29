FROM node:22-alpine AS web
WORKDIR /src/web
COPY web/package*.json ./
RUN npm ci
COPY web ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml ./
COPY maqadi ./maqadi
COPY --from=web /src/maqadi/web ./maqadi/web
RUN pip install --no-cache-dir . && useradd --no-create-home --uid 10001 maqadi
WORKDIR /
USER maqadi
ENTRYPOINT ["python", "-m", "maqadi"]
CMD ["app"]
