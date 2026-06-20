FROM python:3.12-slim

# ffmpeg for audio transcoding; curl/unzip/ca-certificates to fetch Deno.
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Deno is the JavaScript runtime yt-dlp uses (via the yt-dlp-ejs solver scripts,
# pulled in by the yt-dlp[default] extra in requirements.txt) to solve YouTube's
# signature / n challenge. Without it only image formats resolve and playback
# fails with "Requested format is not available". Installed onto PATH.
RUN curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh -s -- --yes && \
    deno --version

WORKDIR /app

# Install Python dependencies first (layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy bot code
COPY bot.py .
COPY db.py .

# Create logs directory
RUN mkdir -p logs

CMD ["python", "bot.py"]
