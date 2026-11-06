FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY dev/server.py /app/server.py
COPY dev/static/ /app/static/
USER 65534:65534
EXPOSE 8080
CMD ["python", "-u", "/app/server.py"]
