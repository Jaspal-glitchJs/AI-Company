FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8000
WORKDIR /app
# Free media tools: FFmpeg (video), Tesseract (OCR of scanned statements)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr curl     && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Kokoro voices (optional: the build carries on with Piper if this platform has no wheel)
RUN (pip install --no-cache-dir kokoro-onnx && mkdir -p /opt/kokoro && cd /opt/kokoro      && curl -fsSLO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx      && curl -fsSLO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin)     || echo "Kokoro not installed; Piper will be used"
COPY . .
RUN mkdir -p tools && [ -d /opt/kokoro ] && ln -sfn /opt/kokoro tools/kokoro || true
RUN useradd --create-home app && mkdir -p /data && chown -R app /data /app
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/healthz')"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
