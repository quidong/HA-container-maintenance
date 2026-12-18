FROM python:3.13-alpine
RUN apk add --no-cache iputils-ping openssh-client-default openssh-keygen
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
WORKDIR /opt
COPY systempflege /opt/systempflege
VOLUME /data
EXPOSE 8100
HEALTHCHECK --interval=60s --timeout=5s CMD wget -qO- http://127.0.0.1:8100/health || exit 1
CMD ["python3", "-m", "systempflege"]
