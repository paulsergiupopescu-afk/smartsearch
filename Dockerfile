FROM python:3.13-slim

# Standard library only: nothing to pip install.
# Optional: build with  --build-arg WITH_YTDLP=1  to add yt-dlp for the YouTube source (also set YOUTUBE=1).
ARG WITH_YTDLP=0
RUN if [ "$WITH_YTDLP" = "1" ]; then pip install --no-cache-dir yt-dlp; fi

WORKDIR /app
COPY app/ /app/

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    LIBRARY_DIR=/media \
    PORT=5031

RUN useradd --uid 1000 --create-home smartsearch && mkdir -p /data && chown smartsearch /data
USER smartsearch

STOPSIGNAL SIGINT
EXPOSE 5031
VOLUME ["/data"]
CMD ["python3", "/app/server.py"]
