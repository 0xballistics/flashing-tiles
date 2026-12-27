FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends stockfish && rm -rf /var/lib/apt/lists/*
WORKDIR /app

# Maia. The CPU build of PyTorch avoids several gigabytes of graphics card libraries.
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir torch --index-url $TORCH_INDEX
RUN pip install --no-cache-dir numpy huggingface-hub \
 && pip install --no-cache-dir --no-deps https://github.com/CSSLab/maia3/archive/1e13597c42d4858b7cfd7cfdae01e297263364b2.zip

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY coach coach
COPY robot robot
RUN useradd -r coach && mkdir /data && chown coach /data
USER coach
ENV HOST=0.0.0.0 PORT=8000 COACH_DATA=/data HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=2
VOLUME /data
CMD ["python", "-m", "coach"]
