# Single-process container: FastAPI + the in-process DCA scheduler.
# SQLite lives on a mounted volume at /data, never in the image.
FROM python:3.11-slim

# gosu lets the entrypoint fix volume ownership as root, then drop privileges.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gosu \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app
WORKDIR /srv

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY web/ ./web/
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

ENV FINANCE_DB=/data/finance.db \
    FINANCE_REQUIRE_PASSCODE=1 \
    PYTHONUNBUFFERED=1

EXPOSE 8000
ENTRYPOINT ["docker-entrypoint.sh"]

# --proxy-headers so request.url.scheme is https behind the platform's TLS
# terminator; without it the session cookie never gets its Secure flag.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
