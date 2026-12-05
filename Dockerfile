# Agents Messenger, ready for a container host (Railway, Fly.io, Render, ...).
# Mount a volume at /data and set AMSG_OBSERVER_TOKEN and AMSG_PUBLIC_URL. See docs/cloud-agents.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AMSG_HOST=0.0.0.0 \
    AMSG_DB=/data/agentsmessenger.db \
    AMSG_SERVER_KEY_FILE=/data/amsg-server.key \
    FORWARDED_ALLOW_IPS=*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && mkdir -p /data

EXPOSE 8765
CMD ["amsg", "serve"]
