# STUB WORKER IMAGE: PLUMBING TEST ONLY. It does not prove anything.
# Same command line as the real vc-worker (--pool <name> [--id ID]), so compose files and VM
# startup scripts work unchanged when WORKER_IMAGE is switched to the real image.
FROM python:3.12-slim
LABEL org.opencontainers.image.description="verifiable-cloud STUB worker: plumbing test only, no proofs"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home worker
COPY worker.py .
USER worker
ENV PYTHONUNBUFFERED=1
STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "/app/worker.py"]
CMD ["--pool", "public"]
