# Resmi hafif Python imaji (Ubuntu VM ve Docker icin hizli kurulum)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_DEBUG=True \
    DJANGO_ALLOWED_HOSTS=* \
    AI_ENABLE_LOCAL_BERT=False

WORKDIR /app

# Hafif bagimliliklar (saniyeler icinde kurulur)
COPY requirements.docker.txt .
RUN pip install --no-cache-dir -r requirements.docker.txt

# Proje dosyalarini kopyala
COPY . .

EXPOSE 8000

# Konteyner baslarken migration + demo verisi (bossa) + Gunicorn calistir
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py seed_demo && gunicorn --bind 0.0.0.0:8000 --workers 2 --timeout 60 core.wsgi:application"]
