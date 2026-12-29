FROM node:22-bookworm-slim AS assets
WORKDIR /build
COPY package.json package-lock.json tailwind.config.js ./
RUN npm ci
COPY tools/assets.cjs tools/tailwind.css ./tools/
COPY app ./app
RUN npm run build

FROM python:3.14-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/joju
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libfontconfig1 \
    fonts-liberation fonts-noto-core fonts-noto-cjk ca-certificates tzdata libgl1 libglib2.0-0t64 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -c "from weasyprint import HTML; assert HTML(string='joju').write_pdf().startswith(b'%PDF')" \
    && useradd --create-home --uid 10001 joju \
    && mkdir instance && chown joju:joju instance
COPY LICENSE THIRD_PARTY.md ./
COPY --from=assets /build/app ./app
COPY migrations ./migrations
COPY docs/STORE_ORDERS.md docs/FILE_CONNECTORS.md docs/BANK_CONNECTORS.md docs/RECEIPT_INBOX.md ./docs/
USER joju
EXPOSE 8000
CMD ["gunicorn", "--config=python:app.worker_hooks", "--bind=0.0.0.0:8000", "--workers=2", "--threads=4", "--timeout=90", "app:create_app()"]
