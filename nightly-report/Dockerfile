FROM python:3.11-slim

WORKDIR /app

# Install dependencies first to leverage Docker layer cache
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

# Cloud Run jobs invoke the container; no port to expose.
ENTRYPOINT ["python", "main.py"]
