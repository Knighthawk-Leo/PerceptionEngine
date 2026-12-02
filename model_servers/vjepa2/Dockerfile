FROM pytorch/pytorch:2.14.0-cuda13.0-cudnn9-runtime

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/root/.cache/huggingface

RUN pip install --break-system-packages "transformers>=4.53" "accelerate>=1.0" "fastapi>=0.115" "uvicorn>=0.30" \
        "python-multipart>=0.0.9" "av>=14"

WORKDIR /app
COPY app.py .
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
