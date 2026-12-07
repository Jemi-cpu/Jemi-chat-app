# PeerWire Cloud Server Dockerfile
FROM python:3.12-slim

WORKDIR /app

# Copy application files
COPY src/ /app/src/

# Expose raw TCP socket port (5000) and HTTP/WebSocket web interface port (8080)
EXPOSE 5000 8080

ENV PYTHONUNBUFFERED=1

CMD ["python", "src/start_cloud.py"]
