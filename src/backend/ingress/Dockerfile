FROM python:3.11-slim

WORKDIR /app

# Install dependencies (path relative to build context = project root)
COPY src/backend/ingress/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Copy entire project (needed for src/ package structure)
COPY . .

ENV PYTHONPATH=/app

CMD ["uvicorn", "src.backend.ingress.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
