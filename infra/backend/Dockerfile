FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app/backend
COPY backend/requirements.lock .
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock
COPY backend/ .
COPY docs/openapi.yaml /app/docs/openapi.yaml
ADD --checksum=sha256:b164c5a22535e40dae08c00271674a67e437ec195098c55fcedf8ffac7ac3c88 https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/swagger-ui-bundle.js /app/backend/swagger/swagger-ui-bundle.js
ADD --checksum=sha256:7eb9f5a125e4bc9b3f0b71869b66d1a3d7c501f972f53d44ef91c2ae6c5bda5e https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/swagger-ui.css /app/backend/swagger/swagger-ui.css
ADD --checksum=sha256:3ed612f41e050ca5e7000cad6f1cbe7e7da39f65fca99c02e99e6591056e5837 https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/favicon-32x32.png /app/backend/swagger/favicon-32x32.png
RUN chmod 0444 /app/backend/swagger/*
USER 10001:10001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log"]
