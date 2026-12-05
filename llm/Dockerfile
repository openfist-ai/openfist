# ---------- GPU-capable base image ----------
# Build arg allows falling back to plain Ubuntu when no NVIDIA runtime
# is available: docker build --build-arg BASE_IMAGE=ubuntu:22.04 .
ARG BASE_IMAGE=nvidia/cuda:12.4.1-runtime-ubuntu22.04
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates \
       curl \
       git \
       python3 \
       python3-pip \
       zstd \
    && rm -rf /var/lib/apt/lists/*

# Install Ollama runtime (detects GPU libs at install time).
# 11dg: PINNED. Unpinned, the version was whatever install.sh served on the day the image was first built
# (0.20.2), and the registry now answers 412 "requires a newer version of Ollama" for gemma4:12b/26b and
# qwen3.6. A pin is a reviewed upgrade: change it here, or --build-arg OLLAMA_VERSION=..., and rebuild.
ARG OLLAMA_VERSION=0.40.6
RUN curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION=${OLLAMA_VERSION} bash \
    && ollama --version

WORKDIR /app

COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

EXPOSE 11434

ENTRYPOINT ["/app/entrypoint.sh"]
