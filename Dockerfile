FROM python:3.11-slim

WORKDIR /srv/metro
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/srv/metro/src

COPY src/ /srv/metro/src/
COPY configs/ /srv/metro/configs/
COPY sample_data/ /srv/metro/sample_data/
COPY tests/ /srv/metro/tests/
COPY README.md /srv/metro/README.md

EXPOSE 8000
CMD ["python3", "-m", "metro_ops_rag.server", "--bind", "0.0.0.0", "--port", "8000"]
