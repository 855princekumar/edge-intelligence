# edge-intelligence: small, non-root, no compilers in the final image.
FROM python:3.12-slim AS build
WORKDIR /src
# ML=0 leaves the random forest out (a smaller image for small devices); correlations and clusters stay.
ARG ML=1
# MEMORY=0 leaves the embedding model out (the memory layer then matches by keywords).
ARG MEMORY=1
COPY requirements.txt requirements-ml.txt requirements-pdf.txt requirements-memory.txt pyproject.toml README.md ./
COPY docker/fetch_model.py ./
COPY edge_intelligence ./edge_intelligence
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
 && if [ "$ML" = "1" ]; then /opt/venv/bin/pip install --no-cache-dir -r requirements-ml.txt; fi \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements-pdf.txt \
 && if [ "$MEMORY" = "1" ]; then /opt/venv/bin/pip install --no-cache-dir -r requirements-memory.txt \
      && /opt/venv/bin/python fetch_model.py /opt/models/all-MiniLM-L6-v2; else mkdir -p /opt/models; fi \
 && /opt/venv/bin/pip install --no-cache-dir --no-deps .

FROM python:3.12-slim
# Pango and fonts for the PDF report (WeasyPrint); nothing else.
RUN apt-get update -q && apt-get upgrade -y -q \
 && apt-get install -y -q --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin ei \
 && mkdir -p /data/reports && chown -R ei:ei /data
COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/models /opt/models
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 EI_OUT_DIR=/data/reports \
    XDG_CACHE_HOME=/tmp/.cache
USER ei
WORKDIR /data
EXPOSE 8077
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8077/health', timeout=4)" || exit 1
ENTRYPOINT ["edge-intelligence"]
CMD ["serve"]
