FROM rust:1.90-slim-bookworm AS core
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY crates ./crates
RUN cargo test --offline --locked && cargo build --offline --locked --release

FROM node:22-bookworm-slim AS ui
WORKDIR /build
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm AS dependencies
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1 \
    POLARS_MAX_THREADS=2 AFQ_DATA_DIR=/var/lib/afq AFQ_REQUIRE_RUST=1 HOME=/tmp
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 afq && useradd --no-create-home --uid 10001 --gid 10001 afq \
    && install -d -m 0750 -o afq -g afq /var/lib/afq
WORKDIR /app
COPY requirements.txt .
RUN --mount=type=cache,target=/tmp/.cache/pip \
    python -m pip install --timeout 90 --index-url https://download.pytorch.org/whl/cpu 'torch==2.11.0+cpu'
RUN --mount=type=cache,target=/tmp/.cache/pip \
    python -m pip install --timeout 90 -r requirements.txt && python -m pip check

FROM dependencies AS runtime
COPY --from=core /build/target/release/libafq_core.so ./target/release/
COPY crates ./crates
COPY afq ./afq
COPY migrations ./migrations
COPY tests ./tests
USER 10001:10001
RUN python -m pytest -q -p no:cacheprovider
COPY --from=ui /build/dist ./web/dist
RUN test -s web/dist/index.html && grep -q 'afq-workbench' web/dist/index.html
CMD ["python","-m","uvicorn","afq.api:app","--host","0.0.0.0","--port","8000"]
