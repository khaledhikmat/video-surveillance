FROM python:3.12-slim

# Install ffmpeg for evidence frame extraction
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:0.8.13 /uv /uvx /bin/

WORKDIR /code

RUN useradd --create-home --uid 10001 appuser

COPY ./pyproject.toml ./README.md ./uv.lock* ./
COPY ./app ./app

RUN uv sync --no-dev \
    && mkdir -p /code/data/evidence \
    && chown -R appuser:appuser /code/data

ENV PATH="/code/.venv/bin:$PATH"
ENV PORT=8000

ARG AGENT_VERSION=0.1.0
ENV AGENT_VERSION=${AGENT_VERSION}

USER appuser

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.fast_api_app:app --host 0.0.0.0 --port ${PORT:-8000}"]
