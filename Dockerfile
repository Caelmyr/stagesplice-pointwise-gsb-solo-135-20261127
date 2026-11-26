ARG INSTALL_BASE=python:3.11-slim
FROM ${INSTALL_BASE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 BIND_ADDRESS=0.0.0.0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 STAGESPLICE_DATA=/data
WORKDIR /app
ARG PIP_INDEX=https://mirrors.cloud.tencent.com/pypi/simple
COPY requirements.txt .
RUN python -m pip install --index-url "$PIP_INDEX" --disable-pip-version-check --no-cache-dir --only-binary=:all: -r requirements.txt && python -m pip check
COPY stagesplice stagesplice
COPY web web
COPY examples examples
COPY app.py .
EXPOSE 8080
CMD ["python", "app.py"]
