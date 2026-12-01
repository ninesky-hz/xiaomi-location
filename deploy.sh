#!/usr/bin/env bash
# 把小米云桥接服务部署到 NAS（fnOS / 群晖 / 任何能跑 Docker 的 Linux）
#
#   ./deploy.sh 192.168.1.100 admin
#   ./deploy.sh 192.168.1.100 admin /vol1/docker/xiaomi-location
#
# 做的事：
#   1. 打包 docker/ 目录
#   2. scp 到 NAS 并解包
#   3. docker compose up -d --build
#   4. 等健康检查通过
#   5. 提示下一步（推 cookie）
#
# 不做的事：不替你输密码（ssh 会自己问），不动 NAS 上已有的其它容器。

set -euo pipefail

NAS_HOST="${1:-}"
NAS_USER="${2:-}"
REMOTE_DIR="${3:-/vol1/docker/xiaomi-location}"
LOCAL_PORT="${HOST_PORT:-8080}"

if [ -z "$NAS_HOST" ] || [ -z "$NAS_USER" ]; then
    echo "用法: ./deploy.sh <NAS地址> <SSH用户> [远端目录]"
    echo "例如: ./deploy.sh 192.168.1.100 admin"
    exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
TARBALL="/tmp/xiaomi-location-docker-$$.tar.gz"

cleanup() { rm -f "$TARBALL"; }
trap cleanup EXIT

echo "==> [1/5] 打包 docker/"
tar -czf "$TARBALL" -C "$HERE" docker
echo "    $(du -h "$TARBALL" | cut -f1)"

echo "==> [2/5] 检查远端（ssh 可能要你输一次密码）"
ssh "$NAS_USER@$NAS_HOST" "docker --version && (docker compose version || docker-compose --version)"

echo "==> [3/5] 上传并解包到 $REMOTE_DIR"
scp "$TARBALL" "$NAS_USER@$NAS_HOST:/tmp/"
ssh "$NAS_USER@$NAS_HOST" "set -e
  sudo mkdir -p '$REMOTE_DIR' 2>/dev/null || mkdir -p '$REMOTE_DIR'
  cd '$REMOTE_DIR'
  tar -xzf /tmp/$(basename "$TARBALL")
  rm -f /tmp/$(basename "$TARBALL")
  [ -f docker/.env ] || cp docker/.env.example docker/.env
  ls -la docker/
"

echo "==> [4/5] 构建并启动"
ssh "$NAS_USER@$NAS_HOST" "set -e
  cd '$REMOTE_DIR/docker'
  if docker compose version >/dev/null 2>&1; then
      docker compose up -d --build
  else
      docker-compose up -d --build
  fi
"

echo "==> [5/5] 等健康检查（最多 90 秒）"
for i in $(seq 1 18); do
    if ssh "$NAS_USER@$NAS_HOST" "curl -fsS -m 4 http://127.0.0.1:8080/health" 2>/dev/null; then
        echo
        echo "✔ 服务已起来：http://$NAS_HOST:$LOCAL_PORT/health"
        echo
        echo "下一步（在你这台电脑上跑，把登录态推过去）："
        echo "    python tools/export_cookies.py --push http://$NAS_HOST:$LOCAL_PORT"
        exit 0
    fi
    sleep 5
    printf "."
done

echo
echo "✘ 90 秒内没等到健康响应。上 NAS 看日志："
echo "    ssh $NAS_USER@$NAS_HOST 'cd $REMOTE_DIR/docker && docker compose logs --tail=80'"
exit 1
