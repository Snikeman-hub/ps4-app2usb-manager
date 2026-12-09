FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY ps4_manager ./ps4_manager

ENV PYTHONUNBUFFERED=1

EXPOSE 8765

CMD ["python3", "-m", "ps4_manager", "gui", "--host", "0.0.0.0", "--port", "8765"]
