FROM denoland/deno:bin-2.5.6 AS deno
FROM python:3.12-slim
COPY --from=deno /deno /usr/local/bin/deno
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl && rm -rf /var/lib/apt/lists/*
# [default] = yt-dlp-ejs (YouTube JS challenge solver, needs Deno above);
# curl-cffi = browser impersonation fallback. Plain yt-dlp got HTTP 403.
RUN pip install --no-cache-dir -U "yt-dlp[default,curl-cffi]"
RUN yt-dlp --version && deno --version
WORKDIR /app
COPY . /app
RUN mkdir -p /app/downloads && chmod -R 777 /app
ENV PORT=7860
EXPOSE 7860
CMD ["python3","server.py"]
