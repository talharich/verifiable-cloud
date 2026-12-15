# vc-worker image (multi-stage, release build).
#
# Build from the REPO ROOT (the worker needs guests/ for programs.json and the guest ELFs):
#   docker build -f worker/Dockerfile -t vc-worker .
# Run:
#   docker run --rm -e CONTROL_URL=http://control:8000 -e REDIS_URL=redis://redis:6379/ \
#     -v /srv/blobs:/blobs vc-worker --pool public
# With S3/MinIO instead of a shared folder:
#   docker run --rm -e CONTROL_URL=... -e REDIS_URL=... -e BLOB_BACKEND=s3 -e S3_ENDPOINT=http://minio:9000 \
#     -e S3_BUCKET=vc-blobs -e AWS_ACCESS_KEY_ID=... -e AWS_SECRET_ACCESS_KEY=... vc-worker --pool public
#
# Versions are pinned to the team toolchain: cargo-risczero / r0vm 3.1.0.

# ---- build stage --------------------------------------------------------------------------
FROM rust:1-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential pkg-config libssl-dev curl git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# RISC Zero toolchain (needed to compile the guest ELFs), pinned to 3.1.0.
ENV PATH="/root/.risc0/bin:/root/.cargo/bin:${PATH}"
RUN curl -L https://risczero.com/install | bash \
    && rzup install cargo-risczero 3.1.0 \
    && rzup install r0vm 3.1.0 \
    && rzup install rust 1.97.0 \
    && rzup install cpp 2024.1.5

WORKDIR /src
COPY guests ./guests
COPY worker ./worker

# Guest ELFs + programs.json, then the worker binaries.
RUN cd worker && cargo build --release --bins \
    && ./scripts/make_programs_json.sh

# Collect only what the runtime needs: binaries, programs.json, and the ELFs it points to.
RUN mkdir -p /out/bin /out/guests \
    && cp worker/target/release/vc-worker worker/target/release/vc-verify worker/target/release/vc-imageid worker/target/release/vc-blob /out/bin/ \
    && cp guests/programs.json /out/guests/ \
    && chmod a+r /out/guests/programs.json \
    && find guests -path '*/riscv32im-risc0-zkvm-elf/release/*.bin' -type f -exec cp --parents {} /out/ \;

# ---- runtime stage ------------------------------------------------------------------------
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libssl3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 worker
COPY --from=build /out/bin/ /usr/local/bin/
COPY --from=build /out/guests/ /opt/vc/guests/
ENV PROGRAMS_JSON=/opt/vc/guests/programs.json \
    BLOB_DIR=/blobs
RUN mkdir -p /blobs && chown worker /blobs
USER worker
# Workers shut down cleanly on SIGTERM (finish current task, drop heartbeat).
STOPSIGNAL SIGTERM
ENTRYPOINT ["vc-worker"]
CMD ["--pool", "public"]
