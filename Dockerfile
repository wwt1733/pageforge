FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN groupadd --gid 10002 svc && useradd --uid 10002 --gid svc --no-create-home --home-dir /app svc && mkdir /app/var && chown svc:svc /app/var
COPY requirements.txt requirements-ocr.txt ./
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
ARG INSTALL_OCR=0
RUN if [ "$INSTALL_OCR" = 1 ]; then apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && python -m pip install --no-cache-dir --disable-pip-version-check -r requirements-ocr.txt; fi
COPY pageforge ./pageforge
COPY web ./web
USER 10002:10002
EXPOSE 8211
ENTRYPOINT ["python", "-m", "pageforge"]
CMD ["serve"]
