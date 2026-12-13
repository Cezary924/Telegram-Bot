FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ffmpeg \
        fonts-dejavu-core fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -version > /dev/null \
    && git config --system --add safe.directory /app

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp

WORKDIR /app/src
CMD ["python", "/app/src/bot.py"]
