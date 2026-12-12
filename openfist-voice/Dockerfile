# 11ga PU4: an exact patch (scripts/pybase.py PINNED_ONLY: torch comes from its own CUDA index; this base moves
# with that lock, later)
FROM python:3.11.18-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libsndfile1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# CUDA runtime libraries for faster-whisper (ctranslate2), as pip wheels rather than a CUDA
# base image: the image stays small and CPU-capable, and the libraries are simply unused
# when no GPU is passed through. The WSL2 overlay mounts libcuda from /usr/lib/wsl/lib and
# this LD_LIBRARY_PATH lets ctranslate2 find cuBLAS/cuDNN where pip put them.
RUN pip install --no-cache-dir nvidia-cublas-cu12 nvidia-cudnn-cu12
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.11/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.11/site-packages/nvidia/cudnn/lib:/usr/lib/wsl/lib

# Pre-download default Piper voice model (small, free, high quality)
RUN mkdir -p /app/voices && \
    curl -L -o /app/voices/en_US-lessac-medium.onnx \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx" && \
    curl -L -o /app/voices/en_US-lessac-medium.onnx.json \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json" && \
    curl -L -o /app/voices/en_US-amy-medium.onnx \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" && \
    curl -L -o /app/voices/en_US-amy-medium.onnx.json \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json" && \
    curl -L -o /app/voices/en_US-ryan-medium.onnx \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium/en_US-ryan-medium.onnx" && \
    curl -L -o /app/voices/en_US-ryan-medium.onnx.json \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/medium/en_US-ryan-medium.onnx.json" && \
    curl -L -o /app/voices/en_GB-alan-medium.onnx \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx" && \
    curl -L -o /app/voices/en_GB-alan-medium.onnx.json \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/en_GB-alan-medium.onnx.json" && \
    curl -L -o /app/voices/en_GB-alba-medium.onnx \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alba/medium/en_GB-alba-medium.onnx" && \
    curl -L -o /app/voices/en_GB-alba-medium.onnx.json \
      "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alba/medium/en_GB-alba-medium.onnx.json"

# Pre-download faster-whisper small model
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"

COPY voice_main.py /app/voice_main.py
COPY transcript_filter.py /app/transcript_filter.py
COPY input_meter.py /app/input_meter.py
COPY tts_process.py /app/tts_process.py

EXPOSE 8095

CMD ["python", "voice_main.py"]
