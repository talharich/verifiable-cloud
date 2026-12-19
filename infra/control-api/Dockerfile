# Runs Part 2's control plane (control/, mounted read-only at /app/control) in compose.
# Dependencies: Part 2's pinned control/requirements.txt (compose passes control/ as the extra build
# context "control"), so compose runs exactly the versions Eisha tested.
FROM python:3.12-slim
COPY --from=control requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && useradd --uid 10001 --create-home vc \
    && mkdir -p /app /blobs /data && chown 10001 /blobs /data
WORKDIR /app
# uid 10001 = the same user as vc-worker, so both can create and delete files in the shared blob folder.
USER 10001
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
# umask 0: the SQLite file and its WAL/SHM files stay readable+writable for the dashboard (uid 1000 in WSL).
CMD ["sh", "-c", "umask 0000 && exec uvicorn control.main:app --host 0.0.0.0 --port 8000"]
