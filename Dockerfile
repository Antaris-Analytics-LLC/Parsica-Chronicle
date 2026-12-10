# Chronicle as a container: the service, for a hosting service or any Docker host.
#
# It holds the code and its packages and nothing else: no store, no token, no key. The store lives on a disk mounted
# at /data, which the hosting service keeps across restarts. The token is a secret setting of the person's own
# account at the hosting service, handed to the container as CHRONICLE_TOKENS when it starts.
#
#     docker build -t chronicle .
#     docker run -e CHRONICLE_TOKENS -v chronicle-store:/data -p 127.0.0.1:8000:8000 chronicle
#
# docs/cloud-details.md, under "On any other Docker host", has the rest.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# The packages first, each at one exact version and checked against its hash, so a change to the code does not
# fetch them again and no build installs a file this list does not name.
COPY deploy/requirements.txt deploy/requirements.txt
RUN python -m pip install --require-hashes -r deploy/requirements.txt

# The code, run from where it lies: nothing is built, so the build needs no packaging tool.
COPY LICENSE NOTICE ./
COPY src ./src

# The account the service runs as, and the chronicle command for the hosting service's shell. The container starts
# as root only to hand the mounted disk to that account, and becomes it before it reads a setting (cloud.py).
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin chronicle \
    && mkdir -p /data \
    && chown chronicle:chronicle /data \
    && printf '#!/bin/sh\nexec python -m parsica_chronicle "$@"\n' > /usr/local/bin/chronicle \
    && chmod 0755 /usr/local/bin/chronicle

ENV PYTHONPATH=/app/src \
    CHRONICLE_STORE_PATH=/data \
    CHRONICLE_RUN_AS=chronicle

# The port it listens on when the hosting service names none in PORT.
EXPOSE 8000

CMD ["python", "-m", "parsica_chronicle", "cloud", "run"]
