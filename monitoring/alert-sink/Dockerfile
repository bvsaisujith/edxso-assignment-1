FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system app && useradd --system --gid app --create-home app \
    && mkdir -p /data && chown app:app /data

COPY monitoring/alert_sink.py /app/alert_sink.py
USER app
EXPOSE 9000
CMD ["python", "/app/alert_sink.py"]
