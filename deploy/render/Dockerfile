# App tier for Render's free web service: nginx load balancer, 2 shortener + 2 redirector
# processes, ZooKeeper and the cron worker under supervisord. PostgreSQL and Redis are
# Render's managed services (see render.yaml). Build context: repository root.
FROM zookeeper:3.9 AS zk

FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends nginx supervisor openjdk-17-jre-headless \
 && rm -rf /var/lib/apt/lists/*

COPY --from=zk /apache-zookeeper-3.9*-bin/lib /opt/zookeeper/lib

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY frontend ./frontend
COPY deploy/render/supervisord.conf deploy/render/nginx.conf deploy/render/zoo.cfg ./deploy/

RUN useradd -m user && chown -R user /srv
USER user

# Small pools: free PostgreSQL allows ~100 connections shared by 5 processes.
ENV DB_POOL_MIN=1 DB_POOL_MAX=3 ZOOKEEPER_HOSTS=127.0.0.1:2181

EXPOSE 10000
CMD ["supervisord", "-c", "/srv/deploy/supervisord.conf"]
