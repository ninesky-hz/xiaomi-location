#!/usr/bin/env bash
# 在宝塔面板所在的 Linux 机器上部署小米云桥接。
#
#   bash deploy-bt.sh                        # 轻量模式（180M 镜像，不要浏览器，等 cookie 注入）
#   bash deploy-bt.sh --browser              # 自带浏览器模式（1.8G，容器内自动登录）
#   bash deploy-bt.sh /www/wwwroot/xiaomi    # 指定目录
#   BT_PORT=18081 bash deploy-bt.sh          # 指定端口
#
# 前提：宝塔「软件商店 → Docker」已装好（docker + docker compose 可用）。
# 这个脚本不碰宝塔自己的配置，只起一个容器。
set -euo pipefail

MODE="slim"
TARGET=""
for a in "$@"; do
  case "$a" in
    --browser) MODE="browser" ;;
    -*) echo "不认识的参数：$a"; exit 1 ;;
    *) TARGET="$a" ;;
  esac
done

TARGET="${TARGET:-/www/wwwroot/xiaomi-location}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${BT_PORT:-18080}"

echo "==> 检查环境"
command -v docker >/dev/null || { echo "没装 docker：宝塔 → 软件商店 → Docker"; exit 1; }

# compose 有两种形态：v2 是 docker 的插件（docker compose），v1 是独立二进制（docker-compose）
if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
  echo "    compose: $($DC version --short 2>/dev/null || echo v2)"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
  # 这个二进制可能是 v1，也可能是 v2 的独立形态（apt 装的 docker-compose-plugin
  # 有时就放成 /usr/bin/docker-compose，于是 docker compose 子命令反而不认）
  _v=$($DC version --short 2>/dev/null || $DC --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
  case "$_v" in
    1.*) echo "    compose: v${_v}（v1，能用，建议升 v2）" ;;
    "")  echo "    compose: docker-compose（版本未知）" ;;
    *)   echo "    compose: v${_v}（独立二进制形态，正常）" ;;
  esac
else
  cat <<'EOS'
!!! 没有 compose，两种修法选一个：

  # 方法 1：装官方插件（Debian/Ubuntu，最省事）
  apt-get update && apt-get install -y docker-compose-plugin

  # 方法 2：手动放二进制（apt 源里没有时）
  mkdir -p /usr/local/lib/docker/cli-plugins
  curl -SL https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64 \
       -o /usr/local/lib/docker/cli-plugins/docker-compose
  chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
  docker compose version     # 验证

  装完再跑一次：bash tools/deploy-bt.sh
EOS
  exit 1
fi

docker ps >/dev/null 2>&1 || { echo "当前用户没权限跑 docker，试试 sudo bash $0"; exit 1; }

echo "==> 端口 ${PORT} 占用检查"
if ss -ltnp 2>/dev/null | grep -q ":${PORT} "; then
  # 自己上一次起的容器在占 —— 重建场景，停掉再继续，不算冲突
  if docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null | grep -q "xiaomi-bridge.*:${PORT}->"; then
    echo "    ${PORT} 被本项目旧容器占用，先停掉再重建"
    if [ -f "${TARGET}/docker/docker-compose.yml" ]; then
      ( cd "${TARGET}/docker" && ${DC} down ) || docker rm -f xiaomi-bridge || true
    else
      docker rm -f xiaomi-bridge || true
    fi
    sleep 2
  else
    echo "!!! ${PORT} 被别的程序占用，换个端口：BT_PORT=18081 bash $0"
    ss -ltnp 2>/dev/null | grep ":${PORT} " || true
    exit 1
  fi
fi

echo "==> 部署到 ${TARGET}（模式：${MODE}）"
mkdir -p "${TARGET}/docker"
# 不用 rsync —— 精简 Debian 往往没装。逐个复制文件即可：
# 只取 docker/ 下的一层文件，data/ 与 .env 一律不碰（前者是线上 cookie，后者是你改过的配置）
find "${SRC}/docker" -maxdepth 1 -type f ! -name '.env' \
     -exec cp -f {} "${TARGET}/docker/" \;

cd "${TARGET}/docker"
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
fi

sed -i "s|^HOST_PORT=.*|HOST_PORT=${PORT}|" .env

# 老版本 .env 里可能没有这三行，sed 会静默什么都不做 —— 补上再改
for k in DOCKERFILE BASE_IMAGE HEADLESS; do
  grep -q "^${k}=" .env || echo "${k}=" >> .env
done

if [ "${MODE}" = "browser" ]; then
  sed -i "s|^DOCKERFILE=.*|DOCKERFILE=Dockerfile.browser|" .env
  sed -i "s|^BASE_IMAGE=.*|BASE_IMAGE=m.daocloud.io/mcr.microsoft.com/playwright/python:v1.49.0-jammy|" .env
  sed -i "s|^HEADLESS=.*|HEADLESS=0|" .env
else
  sed -i "s|^DOCKERFILE=.*|DOCKERFILE=Dockerfile|" .env
  sed -i "s|^HEADLESS=.*|HEADLESS=1|" .env
fi

# 没填账号密码时提醒（只有 browser 模式需要）
if grep -qE '^XIAOMI_PASSWORD=$' .env && [ "${MODE}" = "browser" ]; then
  echo "!!! .env 里 XIAOMI_PASSWORD 还是空的，容器起来也登不进去"
  echo "    编辑 ${TARGET}/docker/.env 填上 XIAOMI_USERNAME / XIAOMI_PASSWORD"
fi

echo "==> 构建并启动（首次拉镜像，几分钟）"
${DC} up -d --build

echo "==> 等健康检查"
for i in $(seq 1 45); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/health" || true)
  if [ "$code" = "200" ]; then
    echo "==> 起来了"
    curl -s "http://127.0.0.1:${PORT}/health"; echo
    break
  fi
  sleep 3
  [ "$i" = "45" ] && { echo "!!! 135 秒还没起来，看日志：${DC} logs --tail=50 xiaomi-bridge"; exit 1; }
done

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "==> 宝塔侧还要做两件事："
echo "  1. 安全 → 放行 ${PORT} 端口（只给局域网用可以不放行）"
echo "  2. 想要域名：网站 → 添加站点 → 反向代理 → http://127.0.0.1:${PORT}"
echo
echo "==> 管理面板：http://${IP:-<本机IP>}:${PORT}/"
if [ "${MODE}" = "browser" ]; then
  echo "==> 容器会自己登录，稍等一两分钟看 /status 的 logged_in"
else
  echo "==> 这个模式没有浏览器，现在需要喂 cookie："
  echo "    在能开浏览器的电脑上执行："
  echo "      python tools/export_cookies.py --push http://${IP:-<本机IP>}:${PORT}"
fi
echo
echo "==> HA 里的「桥接服务地址」填：http://${IP:-<本机IP>}:${PORT}"
echo "    注意：如果 HA 和桥接不在同一台机器，HA_URL 不能写 127.0.0.1"
