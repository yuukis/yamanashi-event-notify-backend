FROM python:3.14-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . ./

# A fixed UID, so that the owner of the mounted instance/ can be set to match.
RUN useradd --uid 10001 --user-group --no-create-home app \
    && install -d -o app -g app instance
USER app

EXPOSE 5000

# Keep a single worker: each one runs its own scheduler, so more workers would
# send duplicate notifications. Use threads for concurrency.
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:5000", \
     "--worker-tmp-dir", "/dev/shm", "--no-control-socket", \
     "--access-logfile", "-", "main:app"]
