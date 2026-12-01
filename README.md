# xiaomi-location — 小米手机定位进 Home Assistant

从 [MagicStarTrace/huawei_cloud](https://github.com/MagicStarTrace/huawei_cloud) 移植。
完整的可行性分析、工作量与路线对比见 **[PORTING.md](PORTING.md)**，
全部接口的实测地图见 **[docs/xiaomi-api-map.md](docs/xiaomi-api-map.md)**。

```
Home Assistant  ←→  xiaomi-location-bridge  ←→  i.mi.com「查找设备」
   自定义集成          docker/xiaomi_api_server.py        小米云私有接口
      ↑                         ↑
   零改动            登录 Playwright / 业务 httpx
```

> **状态：接口已全部实测打通，并且已经跑在 NAS 上。** 2026-11-30 用真账号验证了设备列表、
> 强制定位、响铃/停铃三条主链路，全部 `code=0`；随后部署到 `192.168.1.100:18080`，
> 容器 healthy，`/sync` 与 `/ring` 端到端复验通过。见文末「验证记录」与
> **[docs/NAS-部署.md](docs/NAS-部署.md)** 顶部的实测记录。

## 目录

```
custom_components/xiaomi_cloud/    HA 集成（由华为版改写，py_compile 通过）
docker/xiaomi_api_server.py        后端（FastAPI，登录走 Playwright，业务走 httpx）
docker/Dockerfile                  mcr.microsoft.com/playwright/python 基础镜像
docker/requirements.txt            fastapi / uvicorn / playwright / httpx / pydantic
docker/.env.example                端点与登录参数，全部可覆盖
docs/xiaomi-api-map.md             接口实测地图（端点/命令码/字段/坐标系坑）
tools/                             抓包与验证工具（纯标准库，无需 pip）
PORTING.md                         移植评估与逐文件拆解
```

## 两条路线

### A. 只想追踪自己的小米手机（推荐，10 分钟）

不用这个项目。小米手机装 HA 官方 Companion App，开「始终允许」定位 + 省电策略改「无限制」+ 自启动，
HA 里就自动有 `device_tracker`，还附带电量、WiFi、活动状态和围栏。详见 PORTING.md §5。

### B. 要"云端拉取"（追踪家人手机 / 关机也要最后位置）

```bash
cd docker
cp .env.example .env
docker build -t xiaomi-location-bridge .
docker run -d --name xiaomi-location-bridge -p 8000:8080 \
  --env-file .env -v "$PWD/data:/app/data" xiaomi-location-bridge
curl http://localhost:8000/health
```

首次登录遇到短信/滑块验证码时，把 `.env` 里 `HEADLESS=0`，用带桌面的环境过一次验证，
会话会落在 `data/state.json`，之后复用；cookie 失效时后端会拿内存里的账号密码自动重登。

验证通过（`/sync` 返回 `"code":0` 且带 `devices[]`）后，把 `custom_components/xiaomi_cloud`
放进 HA 的 `custom_components/`，重启，添加集成，地址填 `http://<服务器>:8000`。

## REST 契约（与华为后端一致，插件不用改字段）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 存活探针 |
| GET | `/status` | 登录态、会话年龄、设备数 |
| POST | `/auth/ensure` | `{session_key, username, password}` 触发登录 |
| POST | `/sync` | `{session_key, force_locate}` → `{code, active, devices[]}` |
| POST | `/ring` | `{session_key, device, action}` 让手机响铃（30s 冷却） |
| POST | `/auth/reset` | 清会话 |
| GET | `/debug/probe` | 打印 cookie 名与设备原始结构 |

`devices[]` 字段：`deviceId / deviceAliasName / model / name / is_shared / latitude / longitude / accuracy / battery / ts / is_fresh`
（另附 `shortId / componentId / coordType / address / charging / online / supportCmds / rawLatitude / rawLongitude`）

## 三个必须知道的技术点

1. **`serviceToken` 必须进 POST body**。它在 cookie 里，但小米服务端只认 body 里的那一份，
   不带就 401（响应体为空）。后端已自动注入。
   **而且它会在每次页面加载时被轮换**（实测 364 → 384 字符），旧值立即作废 ——
   所以登录流程必须在所有 `goto` 之后才抓 cookie，登录后不再打开任何页面。
2. **`/find/*` 不需要 `_sign` 签名**。签名只用于 `api.io.mi.com` 的米家 miot 接口，与定位无关。
3. **小米只给 GCJ02/BD09，不给 WGS84**。后端统一转 WGS84 后输出，往返精度 0.0000 米。

## 验证记录

```bash
python tools/test_parse.py        # 离线：历史抓包 body → 解析层单测
python tools/probe_pure_http.py   # 在线：导出 cookie，纯 HTTP 跑通全部接口
python tools/test_live.py         # 在线：直接驱动后端代码里的网络层
```

实测输出：

```
[1] GET 设备列表        code=0 result=ok   解析出 2 台
    - phone        batt=68  online=True   wgs84=30.275376,119.937753  浙江省杭州市余杭区…禹航商城
    - mi_earphones batt=0   online=False  wgs84=30.276415,119.937680  浙江省杭州市余杭区…986号
[2] GET 触发定位 syncMode=2   code=0 isLocating=True
[3] POST 停铃 commandType=7   code=0 desc=成功
全链路通过：网络层 / 解析层 / POST 鉴权都对。
```

## 现状与边界

- HA 集成：已改写完成，`py_compile` 通过，字段 100% 对齐原版
- 后端：设备列表 / 强制定位 / 响铃 / 停铃 / 会话落盘 / 401 自动重登 全部实测可用
- 命令只做响铃/停铃；`remove` / `lost_mode` / `wipe` 等破坏性命令**不实现、不暴露**
- 未验证：历史轨迹接口、多家庭成员场景
- 不建议把后端塞进手机（Termux + proot Debian），理由见 PORTING.md §6

MIT，与上游同协议。
