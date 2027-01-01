FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN DJANGO_DEBUG=1 python manage.py collectstatic --noinput

EXPOSE 8000
CMD sh -c "python manage.py migrate --noinput && python manage.py createcachetable && gunicorn tracker.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 4 --max-requests 500 --max-requests-jitter 50 --timeout 60"
