
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /srv/finops

RUN useradd --create-home --uid 10001 finops

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=finops:finops app ./app

USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

