# Sandbox test runner: runs `python -m pytest` on copies of agent workspaces.
# No network (internal compose network), no secrets, non-root, read-only rootfs.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir "pytest>=8,<10" \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin runner

WORKDIR /app
COPY runner.py test_runner.py ./

USER runner
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=2)"
CMD ["python", "runner.py"]
