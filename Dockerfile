FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY service.py projection.py gateway.py ./
COPY plugins/ ./plugins/
COPY templates/ ./templates/
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "service.py", "/config/profile.yaml"]
