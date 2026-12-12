# 11ga PU4: an exact patch, like a lock pins a package; the night moves it only after the images rebuilt from it
# pass the bench (scripts/pybase.py)
FROM python:3.11.18-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bash \
       ca-certificates \
       curl \
       git \
       nodejs \
       npm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 11ga PU3: exact versions from the lock (scripts/pylocks.py), never "whatever is newest on the day of the build"
COPY requirements.lock.txt /app/requirements.lock.txt
RUN pip install --no-cache-dir -r /app/requirements.lock.txt

COPY runner_main.py /app/runner_main.py

EXPOSE 8090

CMD ["python", "runner_main.py"]