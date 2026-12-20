FROM ghcr.io/astral-sh/uv:0.11.26@sha256:3d868e555f8f1dbc324afa005066cd11e1053fc4743b9808ca8025283e65efa5 AS uv
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 phone \
    && install -d -o phone -g phone -m 0700 \
         /home/phone/.local/share/call-my-agent /home/phone/.cache/call-my-agent/speech

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --no-managed-python --link-mode=copy

COPY LICENSE ./
COPY call_my_agent/ call_my_agent/
# A checkout made with umask 077 can leave root-owned sources unreadable by phone.
RUN chmod -R u=rwX,go=rX LICENSE call_my_agent
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CMA_DOCKER=1
USER phone
EXPOSE 8765
ENTRYPOINT ["python", "-m", "call_my_agent"]
CMD ["serve"]
