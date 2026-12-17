FROM python:3.14-alpine
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt
COPY pflege /opt/pflege
CMD ["python3", "-m", "pflege"]
