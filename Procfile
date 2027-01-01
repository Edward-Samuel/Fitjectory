release: python manage.py migrate --noinput && python manage.py createcachetable
web: gunicorn tracker.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 4 --max-requests 500 --max-requests-jitter 50 --timeout 60
