# NAS 部署（fnOS / 群晖 / 任何 Docker 宿主机）

## ✅ 实测记录（这台 NAS 已经跑起来了）

| 项 | 值 |
| --- | --- |
| 宿主 | 192.168.1.100（飞牛 fnOS，Linux FnDisk，Docker 28.5.2 / Compose v2.40.3） |
| 部署目录 | `/vol1/docker/xiaomi-location` |
| 对外端口 | **18080**（8080 已被 `inventory-system` 占用） |
| 容器 | `xiaomi-bridge`，healthy，`0.0.0.0:18080->8080/tcp` |
| HA 里填的地址 | `http://127.0.0.1:18080` —— 因为 `homeassistant` 容器用的是 **host 网络** |
| 验证结果 | `/sync` → `code=0 active=true`，2 台设备；`/ring` 响铃/停铃均 `code=0 "成功"` |

运维命令（NAS 上 `docker` 要 sudo）：

```bash
cd /vol1/docker/xiaomi-location/docker
sudo docker compose ps
sudo docker compose logs -f --tail=50
sudo docker compose up -d --build     # 改完代码重新部署
sudo docker compose down
```

换 cookie（小米 token 掉线时）：

```bash
# 在有桌面的机器上
python tools/export_cookies.py --push http://192.168.1.100:18080
```

**serviceToken 长度可以当体温计**：`364` = 正常登录态；`384` = 未登录/中间态（此时所有 POST 必 401）。
导出前先确认 Chrome 停在 `i.mi.com/find/`、页面上能看到设备列表，不是停在 `account.xiaomi.com`。

## 0. 已经探到的目标

| 项 | 值 |
| --- | --- |
| 地址 | `192.168.1.100` |
| 系统 | **飞牛 fnOS**（Debian 12，OpenSSH 9.2p1） |
| 管理端口 | `5666`（fnOS 面板） |
| 同机其它服务 | Gitea `:3000`、Emby `:8096`、nginx |
| SSH | `22` 已开放 |

本机在 `192.168.1.10`，同网段直连。

## 1. 必须先搞清楚的一件事：容器里登录不了

小米账号登录会弹人机验证（滑块 + 短信）。容器是无头的，**验证码没地方点**。
在 NAS 上跑 Playwright 登录 = 死路，会一直卡在 `CAPTCHA_REQUIRED`。

所以正确的架构是：

```
有桌面的电脑                       NAS 容器
┌──────────────┐    POST cookie   ┌──────────────────┐
│ Chrome 登录   │ ───────────────► │ 后端（纯 httpx）  │
│ 导出 cookie   │   /auth/import   │ 只出 REST         │
└──────────────┘                  └────────┬─────────┘
                                           │
                                      Home Assistant
```

**浏览器只在「导出 cookie」那一步出现，而且在你自己的电脑上，不在 NAS 上。**
容器里没有浏览器，镜像因此只有 180 MB 而不是 1.8 GB。

代价：cookie 会被服务端轮换（见 §6），失效时要重新导一次，30 秒的事。

## 2. 部署

```bash
cd /d/Ai-Project/xiaomi-location
./deploy.sh 192.168.1.100 <SSH用户>
```

脚本会：打包 → scp → `docker compose up -d --build` → 等健康检查。

想手动来也行：

```bash
scp -r docker/ <用户>@192.168.1.100:/vol1/docker/xiaomi-location/
ssh <用户>@192.168.1.100
cd /vol1/docker/xiaomi-location/docker
cp .env.example .env
docker compose up -d --build
```

第一次构建约 1–3 分钟（拉 `python:3.11-slim` + 装 4 个包）。

## 3. 把登录态推过去

在你自己的电脑上（不是 NAS）：

```bash
python tools/export_cookies.py --push http://192.168.1.100:8080
```

它会：
1. 起一个 Chrome（复用 `.chrome-profile`，登录态还在就不用重新登）
2. CDP 导出全部 `mi.com` cookie
3. **先在本地验一次设备列表** —— 验不过就不推，避免在 NAS 上排查假问题
4. POST 到 `/auth/import`，远端导入后当场再验一次

成功的样子：

```
cookie 10 个，serviceToken 384 字符
本地验证：通过 — 2 台设备: Xiaomi 15, REDMI Clip Neo
推送到 http://192.168.1.100:8080 …
{
  "code": 0,
  "verified": true,
  "service_token_len": 384,
  "devices": [{"name": "Xiaomi 15", "online": true}, ...]
}
```

如果 Chrome 里登录态没了，脚本会把 `i.mi.com/find` 打开，你手动登录一次再重跑。

## 4. 验证

```bash
curl http://192.168.1.100:8080/health
curl http://192.168.1.100:8080/status
curl -X POST http://192.168.1.100:8080/sync \
     -H 'Content-Type: application/json' -d '{}' | head -c 600
```

`/sync` 应当返回两台设备，坐标是 **WGS84**（GCJ02 已反算）。

响铃测试：

```bash
curl -X POST http://192.168.1.100:8080/ring \
     -H 'Content-Type: application/json' \
     -d '{"device":"Xiaomi 15","action":"start"}'
# 手机响 2 秒后
curl -X POST http://192.168.1.100:8080/ring \
     -H 'Content-Type: application/json' \
     -d '{"device":"Xiaomi 15","action":"stop"}'
```

## 5. 接 Home Assistant

1. 把 `custom_components/xiaomi_cloud/` 复制到 HA 的 `config/custom_components/`
2. 重启 HA
3. 设置 → 设备与服务 → 添加集成 → **Xiaomi Cloud**
4. 填：
   - 后端地址：`http://192.168.1.100:8080`
   - 会话密钥：填 `.env` 里的 `API_KEY`（没设就留空）
   - 账号密码：**留空**。cookie 注入模式下用不到，填了反而会触发容器内登录

HA 里会出现两台 `device_tracker`，带电量、地址、`is_fresh` 属性。

## 6. 最重要的运维知识：cookie 会「被轮换」

`serviceToken` **不是按时间过期，是每次页面加载由服务端换新的，旧值立即 401。**

实测：364 字符的 token 在页面重新加载后变成 384 字符，旧的那个直接失效。

所以：

- **别在浏览器里反复刷 `i.mi.com/find`**，每刷一次容器里的 cookie 就废一次。
- 判断失效很简单：容器日志出现 401，或 `/status` 显示 `need_reauth: true`。
- 修复：重跑 `python tools/export_cookies.py --push ...`。

## 7. 排错

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `/health` 通，`/sync` 401 | cookie 过期或被轮换 | 重跑 export_cookies 推送 |
| `/sync` 返回 `need_reauth` | 同上，已自动标记 | 同上 |
| 构建卡在拉镜像 | 国内拉 `python:3.11-slim` 慢 | 给 Docker 配镜像加速，或用 Portainer 导入 |
| 端口被占 | fnOS 上已跑别的 8080 | `.env` 里改 `HOST_PORT=18080` |
| 坐标偏到海里 | 传进来的不是 GCJ02 | 看 `/debug/probe` 的 `coordinate_types` |
| `ImportError: playwright` | 用的是 slim 镜像又调了 `/auth/ensure` | 正常。走 cookie 注入 |
| 容器起不来 | 看日志 | `docker compose logs --tail=80` |

## 8. 安全

- `data/state.json` 里存着完整登录 cookie，`chmod 600`，别放进任何共享目录或同步盘。
- `API_KEY` 建议设一个。填了之后所有写接口都要带，Home Assistant 那边填同一个值。
- 这个容器只需要**出网**访问 `i.mi.com`，不需要任何入站白名单。

---

## 9. 无人值守自动登录（2026-11-30 实测通过）

容器现在能自己登录、自己续期，不再依赖本机导出 cookie。

```
启动 → 15s 后自检 → 无有效登录态就自动登录 → 成功则每 HEAL_INTERVAL 巡检一次
                                              └ 失败则退避重试（30min → 1h → 2h … 上限 6h）
```

实测日志（NAS 上，全程无人工）：

```
13:47:56 WARNING 巡检发现登录态缺失，尝试自动重登
13:47:57 INFO    登录页 URL=https://account.xiaomi.com/fe/service/login?...
13:47:59 INFO    已勾选协议（input.ant-checkbox-input）
13:48:00 INFO    登录成功 user=<XIAOMI_ACCOUNT> token_len=364 cookies=[...]
```

### 三个必须踩过的坑

**① 协议必须点 `input.ant-checkbox-input`，点 label 不算数**

新版登录页是一体式表单（账号/密码/协议同页）。协议没勾上时提交按钮**不是** disabled，
点下去前端直接静默 return —— 页面三分钟一动不动，日志里什么错都没有，看起来像"卡死"。
Playwright 的 `page.click("label.ant-checkbox-wrapper")` 会返回成功，但 checkbox 仍是未选中。
正确写法是点 input 并回读状态：

```python
checked = await page.evaluate(
    "(s) => { const e = document.querySelector(s); if (!e) return false;"
    " e.click(); const c = document.querySelector('input.ant-checkbox-input');"
    " return !!(c && c.checked); }", "input.ant-checkbox-input")
```

**② 验证码检测不能搜关键词**

早期实现是 `page.content()` 里搜「验证码/captcha」。小米登录页内置了 miverify 组件，
那些按钮一直躺在 DOM 里（`display:none`），打包 JS 里也必然出现 captcha 字符串 ——
所以每次都误报 `CAPTCHA_REQUIRED`，白白把一个能过的登录判成风控。
现在只认**可见的** `.miverify_ok_btn`：

```python
await page.evaluate(
    "() => { const e = document.querySelector('.miverify_ok_btn');"
    " return !!(e && (e.offsetWidth || e.offsetHeight)); }")
```

**③ 容器里必须是 headful（Xvfb），headless 必被拦**

`HEADLESS=0` + Dockerfile 里自己拉 Xvfb：

```dockerfile
CMD ["sh","-c","if [ \"$HEADLESS\" = \"0\" ]; then Xvfb :99 -screen 0 1400x900x24 -nolisten tcp & sleep 1; export DISPLAY=:99; fi; exec python /app/xiaomi_api_server.py"]
```

**不要用 `xvfb-run`**：在这个镜像里它能把 Xvfb 拉起来，但迟迟不 exec 真正的进程
（`ps` 里只有 Xvfb、没有 python，容器一直 unhealthy）。自己起 Xvfb 行为可控。

> 注意：`docker exec` 进入容器时**不继承**主进程 shell 里 export 的 `DISPLAY`，
> 手动调试要显式带 `-e DISPLAY=:99`，否则 chrome 会报 `Missing X server or $DISPLAY`。

### 什么时候还需要人工

| 场景 | 是否自动 |
| --- | --- |
| cookie 掉线（401） | ✅ 自动重登 |
| 容器重启、NAS 重启 | ✅ 自动重登 |
| 小米弹人机验证 | ❌ 需要人工过一次，之后照常自动 |
| 改密码 | ❌ 改 `.env` 里的 `XIAOMI_PASSWORD` 后重启容器 |

真弹了验证码时会在 `/app/data/login_captcha.png` 留截图，日志报
`CAPTCHA_REQUIRED: 小米弹出了人机验证`。这时在手机上登录一次小米账号（过掉风控），
容器下一轮自愈就能过。

### 运维命令

```bash
cd /vol1/docker/xiaomi-location/docker

sudo docker compose logs -f --tail=50 xiaomi-bridge   # 看登录/巡检
curl -s http://127.0.0.1:18080/status                 # 看登录态
sudo docker compose restart xiaomi-bridge             # 手动触发一次自愈
sudo docker compose up -d --build                     # 改代码后更新
```

`.env` 里 `HEAL_INTERVAL=1800` 是巡检间隔（秒）。改小会更灵敏，但每次巡检只是打一次
`/find/v3/device/status/list`，没必要太频繁。

## 10. 掉线推送

见 [推送配置.md](推送配置.md)。一句话：后端在登录状态跳变时调 HA 的 notify 服务，手机用 Home Assistant App 收通知（只走 HA，不接第三方通道）。前提是 HA 里已经注册过 mobile_app。
