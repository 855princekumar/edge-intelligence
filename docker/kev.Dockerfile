# Kev (github.com/jaredpalmer/kev, Apache-2.0) on the CPU, for the second
# opinion. PyTorch comes from its CPU-only index first, so the CUDA build
# (several GB) is never pulled. Kev-0.8B is the size that fits a server
# without a GPU; the weights download on first start into /cache.
FROM python:3.12-slim
RUN apt-get update -q && apt-get upgrade -y -q && apt-get install -y -q --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10002 --home-dir /cache --shell /usr/sbin/nologin kev \
 && mkdir -p /cache && chown kev:kev /cache
RUN pip install --no-cache-dir "torch>=2.6,<2.9" --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir "kev[serve] @ git+https://github.com/jaredpalmer/kev@kev-1.0"
ENV HF_HOME=/cache PYTHONUNBUFFERED=1 KEV_MODEL=jaredpalmer/kev-0.8b
USER kev
EXPOSE 8009
CMD ["sh", "-c", "exec python -m kev.serve --run \"$KEV_MODEL\" --device cpu --host 0.0.0.0 --port 8009"]
