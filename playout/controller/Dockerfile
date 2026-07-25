FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/controller

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && addgroup --system --gid 10001 zoom \
    && adduser --system --uid 10001 --ingroup zoom --home /nonexistent zoom

COPY controller.py .

USER zoom

CMD ["python", "controller.py"]
