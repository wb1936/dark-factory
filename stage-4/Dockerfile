FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 DATA_DIR=/data
RUN useradd --system --no-create-home exposure && install -d -o exposure /data
WORKDIR /app
COPY exposure ./exposure
USER exposure
EXPOSE 8080
CMD ["python", "-m", "exposure"]
