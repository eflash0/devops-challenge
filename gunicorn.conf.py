"""Gunicorn settings for the container. Tunables come from the environment."""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8080')}"

# 2 workers x 4 threads is plenty for this API and fits the pod's memory limit.
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))

timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))
# Less than the pod's terminationGracePeriodSeconds (30s) minus the preStop sleep (5s),
# so in-flight requests finish before the kubelet sends SIGKILL.
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "20"))
keepalive = 5

# Worker heartbeat files on tmpfs: works with a read-only root filesystem.
worker_tmp_dir = "/dev/shm"

# Logs to stdout/stderr for the container runtime to collect.
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info")

# gunicorn's runtime control socket is unused here; disabling it avoids a stray
# writable socket and an error on the read-only filesystem.
control_socket_disable = True
