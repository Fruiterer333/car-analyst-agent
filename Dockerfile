FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent agent
COPY tools tools
COPY semantic semantic
COPY dataset dataset
COPY semantic_v2 semantic_v2
COPY evals evals
COPY config config
COPY server server
RUN mkdir -p data runs reports server/data && useradd --uid 10001 --create-home demo && chown -R demo:demo /app
USER demo
EXPOSE 8000
CMD ["python", "-m", "server.container"]
