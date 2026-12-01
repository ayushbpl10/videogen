FROM node:22-bookworm-slim

ARG OPENREELS_REF=edc1c973634a3e179a527d00857b85de7b52a1dd

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg git ca-certificates tini fonts-dejavu-core \
    python3 python3-venv python3-pip \
    libnss3 libdbus-1-3 libatk1.0-0 libgbm-dev libasound2 libxrandr2 \
    libxkbcommon-dev libxfixes3 libxcomposite1 libxdamage1 libatk-bridge2.0-0 libcups2 \
  && rm -rf /var/lib/apt/lists/*

# --- OpenReels (MIT): research -> script -> TTS -> visuals -> Remotion render ---
WORKDIR /opt/openreels
RUN git init -q . \
 && git remote add origin https://github.com/tsensei/OpenReels.git \
 && git fetch -q --depth 1 origin ${OPENREELS_REF} \
 && git checkout -q FETCH_HEAD \
 && rm -rf .git
# Upstream documents --no-music/--no-video/--no-stock-verify but never registers them; add them.
RUN sed -i 's|^    \.option("--usage"|    .option("--no-music", "Disable music").option("--no-video", "Disable AI video").option("--no-stock-verify", "Disable stock verification")\n    .option("--usage"|' src/cli/args.ts \
 && grep -q -- '--no-video' src/cli/args.ts
ARG PNPM_VERSION=10.34.9
ENV ONNXRUNTIME_NODE_INSTALL_CUDA=skip
RUN corepack enable && corepack prepare pnpm@${PNPM_VERSION} --activate && pnpm install --frozen-lockfile --filter=!docs
RUN pnpm exec remotion browser ensure

# --- videogen: scheduler + uploaders ---
WORKDIR /app
COPY requirements.txt ./
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
COPY videogen ./videogen
COPY config ./config

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    OPENREELS_DIR=/opt/openreels \
    DATA_DIR=/data \
    TOPICS_FILE=/app/config/topics.yaml \
    TZ=UTC

RUN mkdir -p /data
VOLUME ["/data"]
ENTRYPOINT ["/usr/bin/tini", "--", "python3", "-m", "videogen"]
CMD ["serve"]
