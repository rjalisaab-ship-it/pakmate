FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir yt-dlp
WORKDIR /app
COPY . /app
RUN mkdir -p /app/downloads && chmod -R 777 /app
ENV PORT=7860
EXPOSE 7860
CMD ["python3","server.py"]
