FROM python:3.13-alpine

ARG BUILD_VERSION
ARG BUILD_ARCH
LABEL io.hass.type="app" io.hass.version="${BUILD_VERSION}" io.hass.arch="${BUILD_ARCH}"

RUN apk add --no-cache tzdata
COPY vorrat.py /vorrat.py
CMD ["python3", "-I", "-u", "/vorrat.py"]
