# 默认镜像：不含浏览器（约 180 MB，冷启动 3 秒）
#
# 为什么默认不带 Playwright：
#   NAS / fnOS / 群晖这类机器没有桌面，容器里一弹小米人机验证就卡死，
#   根本没法交互。正确做法是在有桌面的机器上导出一次 cookie 注进来
#   （tools/export_cookies.py + POST /auth/import），之后全靠 httpx。
#
# 需要在容器里跑浏览器登录时，改用 Dockerfile.browser。

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    DATA_DIR=/app/data \
    PORT=8080 \
    HEADLESS=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-slim.txt /app/requirements-slim.txt
RUN pip install --no-cache-dir -r /app/requirements-slim.txt

COPY xiaomi_api_server.py /app/xiaomi_api_server.py
COPY admin.html /app/admin.html

RUN mkdir -p /app/data
VOLUME ["/app/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=6s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4).status==200 else 1)"

CMD ["python", "/app/xiaomi_api_server.py"]
