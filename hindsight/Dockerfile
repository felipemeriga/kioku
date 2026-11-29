FROM python:3.12-slim-bookworm
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY hindsight/requirements.txt ./requirements.txt
RUN uv pip install --system --no-cache -r requirements.txt
COPY hindsight/patch_vendor.py /tmp/patch_vendor.py
RUN python /tmp/patch_vendor.py
COPY hindsight/kioku_hindsight ./kioku_hindsight
ENV PYTHONPATH=/app HINDSIGHT_API_HOST=0.0.0.0 HINDSIGHT_API_PORT=8888
CMD ["hindsight-api"]
