FROM python:3.12-slim

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api api
COPY ledger ledger
COPY ml ml
COPY static static
COPY feature_spec.py .
RUN python ml/generate_data.py && python ml/train.py

RUN useradd --system --create-home appuser && mkdir -p /app/data && chown appuser /app/data
USER appuser
VOLUME ["/app/data"]
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
