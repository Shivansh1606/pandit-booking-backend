FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN addgroup --system django && adduser --system --ingroup django django

COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY . .
RUN LOAD_DOTENV=False DEBUG=True USE_SQLITE=True SECRET_KEY=build-only-docker-secret-key-not-used-at-runtime-123456789 \
    python manage.py collectstatic --noinput && chown -R django:django /app

USER django

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "60", "--access-logfile", "-"]
