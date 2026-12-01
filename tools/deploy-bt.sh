#!/usr/bin/env bash
# 在宝塔面板所在的 Linux 机器上部署小米云桥接。
#
#   bash deploy-bt.sh                    # 部署到当前目录 ./xiaomi-location
#   bash deploy-bt.sh /www/wwwroot/xiaomi
#
# 前提：宝塔「软件商店 → Docker」已装好（docker + docker compose 可用）。
# 这个脚本不碰宝塔自己的配置，只起两个容器，端口冲突与否自己核对。
set -euo pipefail

TARGET="${1:-/www/wwwroot/xiaomi-location}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${BT_PORT:-18080}"

echo "==> 检查环境"
command -v docker >/dev/null || { echo "没装 docker：宝塔 → 软件商店 → Docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "没有 docker compose 插件，宝塔里升级 Docker 到最新"; exit 1; }
docker ps >/dev/null 2>&1 || { echo "当前用户没权限跑 docker，试试 sudo bash $0"; exit 1; }

echo "==> 端口 ${PORT} 占用检查"
if ss -ltnp 2>/dev/null | grep -q ":${PORT} "; then
  echo "!!! ${PORT} 已被占用，换个端口：BT_PORT=18081 bash $0"
  ss -ltnp 2>/dev/null | grep ":${PORT} " || true
  exit 1
fi

echo "==> 部署到 ${TARGET}"
mkdir -p "${TARGET}"
rsync -a --delete --exclude 'data' --exclude '.git' --exclude '__pycache__' \
      "${SRC}/docker/" "${TARGET}/docker/"

cd "${TARGET}/docker"
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "==> 已生成 .env，务必改这三项再继续："
  echo "    HOST_PORT=${PORT}（脚本已自动写好）"
  echo "    XIAOMI_USERNAME / XIAOMI_PASSWORD"
  echo "    DOCKERFILE=Dockerfile.browser（要它自己登录就必须用这个）"
  sed -i "s/^HOST_PORT=.*/HOST_PORT=${PORT}/" .env
fi

echo "==> 构建并启动（首次约 2-5 分钟，要拉 playwright 镜像）"
docker compose up -d --build

echo "==> 等健康检查"
for i in $(seq 1 45); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/health" || true)
  if [ "$code" = "200" ]; then
    echo "==> 起来了"
    curl -s "http://127.0.0.1:${PORT}/health"; echo
    break
  fi
  sleep 3
  [ "$i" = "45" ] && { echo "!!! 135 秒还没起来，看日志：docker compose logs --tail=50 xiaomi-bridge"; exit 1; }
done

echo
echo "==> 宝塔侧还要做两件事："
echo "  1. 安全 → 放行 ${PORT} 端口（只给局域网用的话可以不放行）"
echo "  2. 想要域名：网站 → 添加站点 → 反向代理 → http://127.0.0.1:${PORT}"
echo
echo "==> HA 里填：base_url = http://<这台机器的IP>:${PORT}"
