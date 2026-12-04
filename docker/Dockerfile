ARG PYTHON_IMAGE=public.ecr.aws/docker/library/python:3.12-slim
FROM ${PYTHON_IMAGE}

RUN apt-get update \
    && apt-get install -y --no-install-recommends cups-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY docker/printers.allow /app/printers.allow
COPY print_samba.sh /app/print_samba.sh

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PRINTERS_FILE=/app/printers.allow \
    PRINT_SAMBA_SCRIPT=/app/print_samba.sh \
    DATA_DIR=/data \
    CUPS_SERVER=/run/cups/cups.sock

EXPOSE 8048

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8048"]
