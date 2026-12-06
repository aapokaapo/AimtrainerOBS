# syntax=docker/dockerfile:1.7
#
# AimtrainerOBS: overlay + web control panel, reading the game from OBS over
# the network. Built for the NanoPi R6C / any RK3588 board (uses the NPU) and
# for ordinary PCs (arm64 / amd64; PaddleOCR on the CPU).
#
#   docker compose up -d --build
#
# Build args:
#   NPU=0   skip converting the models for the Rockchip NPU (faster build)

ARG PYTHON=3.12
# airockchip/rknn-toolkit2 commit and version of the NPU tools.
ARG RKNN_COMMIT=2c723177a94fac65cbc036d722907ddbc91980cf
ARG RKNN_VERSION=2.5.0

# ---------------------------------------------------------------------------
# 1) PaddleOCR (PP-OCRv3) models as ONNX. Runs on the build machine.
FROM --platform=$BUILDPLATFORM python:${PYTHON}-slim AS models
RUN pip install --no-cache-dir onnxruntime
COPY tools/fetch_models.py /src/tools/fetch_models.py
RUN python /src/tools/fetch_models.py --dir /models

# ---------------------------------------------------------------------------
# 2) The same models converted for the RK3588 NPU. The conversion tool runs
#    on x86_64 and aarch64, so this also runs natively on the build machine;
#    the .rknn files work on any RK3588.
FROM --platform=$BUILDPLATFORM python:${PYTHON}-slim AS rknn
ARG NPU=1
ARG RKNN_COMMIT
ARG RKNN_VERSION
COPY --from=models /models /models
COPY aimtrainer_overlay /src/aimtrainer_overlay
COPY tools /src/tools
RUN set -e; mkdir -p /out; \
    if [ "$NPU" != "1" ]; then echo "NPU=0: skipping RKNN conversion"; exit 0; fi; \
    arch=$(uname -m); \
    case "$arch" in \
      x86_64)  dir=x86_64; sha=037765a9051df0031679b853698da11f36d28333e1d65f0c87516d06ee39eb33; \
               torch_index="--index-url https://download.pytorch.org/whl/cpu";; \
      aarch64) dir=arm64;  sha=28907b3d07395cda1bb587f40e3e742bd1fa0c546165392f63035f4b9d5cc262; \
               torch_index="";; \
      *) echo "No RKNN toolkit for $arch: NPU models not built"; exit 0;; \
    esac; \
    whl="rknn_toolkit2-${RKNN_VERSION}-cp312-cp312-manylinux_2_17_${arch}.manylinux2014_${arch}.whl"; \
    python -c "import urllib.request,sys; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
      "https://github.com/airockchip/rknn-toolkit2/raw/${RKNN_COMMIT}/rknn-toolkit2/packages/${dir}/${whl}" "/tmp/${whl}"; \
    echo "${sha}  /tmp/${whl}" | sha256sum -c -; \
    pip install --no-cache-dir torch==2.2.2 $torch_index; \
    pip install --no-cache-dir "/tmp/${whl}"; \
    cd /src && python tools/convert_rknn.py --dir /models; \
    cp /models/*.rknn /out/

# ---------------------------------------------------------------------------
# 3) Runtime image.
FROM python:${PYTHON}-slim
ARG TARGETARCH
ARG RKNN_COMMIT
ARG RKNN_VERSION
ENV PYTHONUNBUFFERED=1 \
    AIMTRAINER_CONFIG=/data/config.json \
    AIMTRAINER_HOST=0.0.0.0
WORKDIR /app
COPY requirements-docker.txt .
RUN pip install --no-cache-dir -r requirements-docker.txt
# NPU runtime (arm64 only): rknn-toolkit-lite2 and librknnrt.so.
RUN set -e; if [ "$TARGETARCH" = "arm64" ]; then \
      base="https://github.com/airockchip/rknn-toolkit2/raw/${RKNN_COMMIT}"; \
      whl="rknn_toolkit_lite2-${RKNN_VERSION}-cp312-cp312-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"; \
      python -c "import urllib.request,sys; [urllib.request.urlretrieve(u, p) for u, p in zip(sys.argv[1::2], sys.argv[2::2])]" \
        "$base/rknn-toolkit-lite2/packages/$whl" "/tmp/$whl" \
        "$base/rknpu2/runtime/Linux/librknn_api/aarch64/librknnrt.so" /usr/lib/librknnrt.so; \
      echo "5cea0e6ff6e52974debf21719b4499803b5ab62550107274e709846531bf53e1  /tmp/$whl" | sha256sum -c -; \
      echo "4b6cc575bedf8952b13db4b1190fa3b3d2ac213f00be774ff6ccd19d651970c0  /usr/lib/librknnrt.so" | sha256sum -c -; \
      pip install --no-cache-dir "/tmp/$whl" && rm "/tmp/$whl"; \
    fi
COPY --from=models /models /app/models
COPY --from=rknn /out/ /app/models/
COPY aimtrainer_overlay /app/aimtrainer_overlay
COPY overlay /app/overlay
COPY tools /app/tools
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/state', timeout=4)"
CMD ["python", "-m", "aimtrainer_overlay", "run"]
