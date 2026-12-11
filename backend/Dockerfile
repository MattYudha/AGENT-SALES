# Satu image untuk semua service backend; perintah start berbeda per service
# (lihat infra/docker-compose.yml atau deploy/railway/*.toml). Build context = root repo.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN useradd --create-home --uid 10001 app
WORKDIR /srv

COPY packages/ara_common /srv/packages/ara_common
COPY backend /srv/backend
RUN pip install /srv/packages/ara_common /srv/backend

WORKDIR /srv/backend
USER app
EXPOSE 8000
CMD ["python", "-c", "print('set start command per service')"]
