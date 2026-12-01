# 移植评估：huawei_cloud → 小米

> 源项目：[MagicStarTrace/huawei_cloud](https://github.com/MagicStarTrace/huawei_cloud)（16★，Python，最后提交 2026-02-26）
> 本文回答的是：**能不能把这套东西变成"小米手机定位进 Home Assistant"**。

---

## ⚡ 实测更新（2026-11-30，已完成验证）

原始评估里"后端要重写 60%"这个判断，在拿到真账号抓包之后缩水了：

**小米云的接口比华为简单，而且登录之后纯 HTTP 就能跑完，Playwright 只在登录时要。**

实测打通的完整链路：

| 能力 | 端点 | 状态 |
| --- | --- | --- |
| 设备列表 + 位置 + 电量 | `GET /find/v3/device/status/list` | ✅ 200 |
| 强制设备上报定位 | `GET /find/v3/device/status?syncMode=2` | ✅ 200 |
| 响铃 / 停铃 | `POST /find/v2/device/command/send` `commandType=6/7` | ✅ 200 |
| 家庭成员 | `GET /find/v2/device/family/list` | ✅ 200 |

三个决定性发现：

1. **`serviceToken` 是 POST 的硬门槛** —— 它在 cookie 里（364 字符），但必须放进 **body**，
   否则 401 且响应体为空。这是整个移植里最容易卡死的地方。
2. **`/find/*` 不需要 `_sign` 签名** —— 签名只用于 `api.io.mi.com` 的米家 miot 接口，
   定位功能完全不碰那套 RC4/AES。
3. **小米只给 GCJ02 / BD09，不给 WGS84** —— HA 按 WGS84 消费，后端必须反算。
   实测往返精度 0.0000 米。

架构因此简化成：

```
Home Assistant  ←→  后端（FastAPI）  ←→  i.mi.com/find/*
       ↑                  ↑
   零改动         登录用 Playwright（一次性 + 401 重登）
                  业务用 httpx（纯 cookie + form，不开关浏览器）
```

详细接口地图见 [`docs/xiaomi-api-map.md`](docs/xiaomi-api-map.md)，全部条目均为真机抓包实测，不是推测。

验证方式（可复现）：

```bash
python tools/test_parse.py        # 离线：用历史抓包 body 验解析层
python tools/probe_pure_http.py   # 在线：导出 cookie，纯 HTTP 跑通全部接口
python tools/test_live.py         # 在线：直接驱动后端代码里的网络层
```

---

## 0. 先纠正一个前提

这个项目**不是手机 App，装不进任何手机，也不需要装**。

```
Home Assistant  ←→  后端服务（Docker + Playwright）  ←→  华为云空间「查找设备」
   ↑ 自定义集成 2 117 行        ↑ 2 817 行                 ↑ 网页版私有接口
```

它跑在 NAS / 软路由 / 服务器上，靠 **华为账号** 去 `cloud.huawei.com` 的网页版「查找设备」抓位置。
手机端唯一的要求是：**开着"查找设备"开关 + 联网**。所以"移植到小米手机"这个说法要拆成两个真问题：

| 你真正想问的 | 正确解法 |
| --- | --- |
| 我的手机换成小米了，想让 HA 追踪它 | **路线 A**：官方 Companion App，10 分钟 |
| 我想复刻这套"云端拉取"的能力，只是换成小米云 | **路线 B**：重写后端，本文主体 |
| 我想把这个 Python 程序装到小米手机上跑 | 路线 C，能跑但不值得，见文末 |

---

## 1. 代码解剖：三层，只有中间一层需要重做

| 层 | 文件 | 行数 | 是否与品牌绑定 |
| --- | --- | --- | --- |
| HA 集成 | `custom_components/huawei_cloud/*.py` | 2 117 | ❌ 纯通用：轮询、实体、坐标转换、高德逆地理 |
| 后端桥接 | `docker/playwright_api_server.py` | 2 817 | ✅ **全部绑定**，华为独有的登录 + 私有 API |
| 云端 | `cloud.huawei.com/findDevice/*` | — | ✅ 小米需要换成 `i.mi.com/find/*` |

**结论：HA 侧几乎零成本，后端侧要重写 60%。**

后端里华为专属的东西，全在这几处：

```
docker/playwright_api_server.py:43-45    FIND_DEVICE_URL / ENTRY_URL / MOBILE_URL
docker/playwright_api_server.py:657      login_huawei()  —— 登录整段
docker/playwright_api_server.py:691      selectors_user / selectors_pwd / login_selectors
docker/playwright_api_server.py:1209     call_huawei_api()  —— 带 cookie 调私有接口
docker/playwright_api_server.py:471      /findDevice/getHomeData
docker/playwright_api_server.py:505      /findDevice/getMobileDeviceList
docker/playwright_api_server.py:1717     /findDevice/locate
docker/playwright_api_server.py:1753     /findDevice/queryLocateResult
docker/playwright_api_server.py:2677     /findDevice/portalBellReq  （响铃）
```

这套 API 是作者从 `cloud.huawei.com.har` 抓包抠出来的（源码 2674 行原话：`# HAR 来源: cloud.huawei.com.har`）。

---

## 2. 已完成：本目录里的东西

`custom_components/xiaomi_cloud/` 是从华为版**自动改写**出来的，已编译通过：

```bash
# 实际执行的改写（可复现）
sed -i -e 's/huawei_cloud/xiaomi_cloud/g' \
       -e 's/HuaweiRingButton/XiaomiRingButton/g' \
       -e 's/HuaweiTrackerEntity/XiaomiTrackerEntity/g' \
       -e 's/Huawei/Xiaomi/g' \
       -e 's/huawei_/xiaomi_/g' \
       -e 's/cloud\.huawei\.com/i.mi.com/g' \
       -e 's/华为云/小米云/g' -e 's/华为/Xiaomi/g'  <每个文件>
```

改动清单：

- `manifest.json` → `domain: xiaomi_cloud`、名称、logger
- `const.py` → `DOMAIN`、`ATTR_*` 不变（**关键：字段名一个没改，后端只要吐同样的 JSON，插件就通**）
- `device_tracker.py` → `XiaomiTrackerEntity`、slug 前缀 `xiaomi_`；WGS84→GCJ02 转换原样保留（数学通用）
- `sensor.py` / `button.py` / `config_flow.py` → 仅品牌文案
- `translations/zh-Hans.json`、`strings.json`、`services.yaml`、`hacs.json` → 文案

**HA 插件侧因此实际零改造**：`/status` `/auth/ensure` `/sync` `/ring` 四个端点、`code=990` 的鉴权语义、`devices[]` 的 `deviceId/latitude/longitude/battery/ts/is_fresh` 字段全部照旧。

---

## 3. 待做：小米后端的三块硬骨头

`docker/xiaomi_api_server.py` 已给出可运行骨架，三块按难度排序：

### 3.1 登录（难度 ★★☆，1 天）

小米账号登录比华为多一道坎：**`account.xiaomi.com` 的两步式表单 + 高频短信验证**。

```
GET  https://account.xiaomi.com/pass/serviceLogin?sid=i.mi.com&_json=true
  → 响应体带 "&&&START&&&" 前缀（要 strip 后才是 JSON），含 _sign
POST https://account.xiaomi.com/pass/serviceLoginAuth2
     sid=i.mi.com & user=<账号> & hash=<MD5(密码).upper()> & _sign=<上一步>
  → {userId, ssecurity, passToken, location, code:0}
GET  <location>            → Set-Cookie: serviceToken
GET  https://i.mi.com/sts?sid=i.mi.com&_json=true
  → {"code":0,"data":{"sid":"…","userId":…}}
```

这套流程 `micloud`（PyPI 0.6，2022-12）已经实现过，可直接抄它的 `_login_step1/2/3`——
但注意它拿的是**米家设备列表**（`api.io.mi.com/app/home/device_list`），**不含手机定位**，
手机定位必须走 `i.mi.com/find/*`。

> 骨架里选的是 Playwright 走网页版，理由和原作者一样：**验证码只有浏览器能过**。
> 纯 HTTP 走 `serviceLoginAuth2` 一旦触发风控就是死路，而 Playwright 可以停下来等人手动过验证码。

### 3.2 私有接口对位（难度 ★★★，0.5–2 天）

必须在**真账号 + 浏览器 F12**下抓一遍 `i.mi.com/find`，产出 HAR，然后填这几个常量：

| 用途 | 骨架里的默认值（待校准） | 抓包验证点 |
| --- | --- | --- |
| 设备列表 | `GET https://i.mi.com/find/device/full/status` | 返回里有没有 `position.latitude` |
| 触发定位 | `POST https://i.mi.com/find/device/status/locate` | 手机是否会响一声/亮屏 |
| 定位结果 | `GET https://i.mi.com/find/device/status/locate/result` | 轮询 2s，几轮后 `timeStamp` 变新 |
| 响铃 | `POST https://i.mi.com/find/device/alert/start` | 手机是否响铃 |

**不确定的地方我全部做成环境变量了**（`XIAOMI_EP_*`），抓包后不用改代码。
部署后先开 `GET /debug/probe`，它会打印 cookie 名、`sid` 长度、设备列表的原始 key 和第一条设备样本——
照着这个对齐 `_extract_devices()` 里的字段名即可。

### 3.3 风控与稳定性（难度 ★★★，长期）

| 坑 | 表现 | 对策 |
| --- | --- | --- |
| 异地/新 IP 登录 | 强制短信验证码 | `HEADLESS=0` + VNC 人工过一次，会话落盘复用 |
| `serviceToken` 短期失效 | `code 401/990` | 骨架里 `SESSION_TTL=6h` 软过期 + 401 自动置 `need_reauth` |
| 设备离线 | 返回上次位置 | 插件侧 `_device_cache_ttl=3600` 已处理，不用改 |
| 小米 2024 后加的 `_sign` 签名 | 接口 403 | 只走 Playwright 页面内 fetch（`page.request`），签名由页面 JS 自己算 |

最后一条是关键设计：骨架里 `_mi_get / _mi_post` 都**在已登录的浏览器上下文里发请求**，
而不是用 `requests` 裸调。这样小米后续加的任何前端签名/指纹，都自动被浏览器带上。

---

## 4. 工作量与可行性结论

| 项 | 结论 |
| --- | --- |
| 能不能做 | **能**。架构不需要重新设计，华为那套双端分离就是为了换数据源准备的 |
| HA 插件 | 已完成，0 行手写 |
| 后端骨架 | 已完成，约 430 行，编译通过 |
| 剩余工作 | 抓包对位（0.5–2 天）+ 登录调选择器（0.5–1 天）+ 跑一周看风控 |
| 失败风险 | 中。小米云对第三方自动化比华为敏感，且接口无文档、随时变 |
| 值不值得 | **多数人不值得**——见下节 |

---

## 5. 路线 A vs 路线 B：先看清再动手

| | A. Companion App | B. 本项目（云端拉取） |
| --- | --- | --- |
| 装在哪 | 小米手机上装 App | 服务器上跑 Docker |
| 上线时间 | **10 分钟** | 2–3 天 |
| 定位来源 | 手机 GPS 直报 | 云端"查找设备"缓存的最后位置 |
| 实时性 | 秒级，可配移动上报 | 分钟级，位置可能是几分钟前 |
| 精度 | `gps` / `high_accuracy` | 取决于云端，通常 10–100 m |
| 附带数据 | 电量、充电、WiFi SSID、活动状态、地理围栏、通知、TTS | 电量 + 地址 + 响铃 |
| 手机没网/关机 | ❌ 没数据 | ✅ 有最后位置（这才是它的真价值） |
| 追踪别人的手机 | ❌ 装不了 | ✅ 账号授权即可 |
| 省电影响 | 需把 App 加入"无限制"白名单 | 手机端零负担 |

**一句话**：追踪自己的手机 → 用 A；追踪家人手机 / 需要关机也能知道最后位置 / 不想让人发现装了东西 → 才值得走 B。

### 路线 A 落地（小米 / HyperOS 专属注意点）

1. 装 HA Companion（[GitHub Releases](https://github.com/home-assistant/android/releases) 或应用商店）
2. 设置 → 应用管理 → Home Assistant → **省电策略 = 无限制**；**自启动 = 开**
3. 权限 → 位置 → **始终允许** + 打开**精确位置**
4. App 内 → 设置 → 传感器 → 打开 `Location`、`Battery level`、`WiFi connection`、`Activity`
5. HA 里自动出现 `device_tracker.<手机名>`，围栏、电量告警、到家自动化全部可用

HyperOS 的坑：`手机管家 → 应用管理 → 权限 → 后台弹出界面` 也要给，否则后台任务会被冻结；
另外"关闭电池优化"要在 `设置 → 应用 → 特殊权限 → 电池优化`里单独再确认一次。

---

## 6. 路线 C：把后端塞进手机（不建议）

Termux 里跑 `playwright` 需要 `proot-distro` 装 Debian + Chromium，能跑通，但：

- ARM64 上没有官方 chromium 包，得用 `chromium-browser` 变通，版本漂移后 Playwright 直接报协议不兼容
- 手机一锁屏，Android 就把进程挂起，定时轮询形同虚设（除非常驻前台通知 + 关电池优化）
- 结论：**同一个 Docker 镜像放 NAS/树莓派上 5 分钟搞定的事，手机上要折腾半天还不稳**

---

## 7. 下一步（按顺序）

```bash
# 1. 起后端
cd docker
cp .env.example .env
docker build -t xiaomi-location-bridge .
docker run -d --name xiaomi-location-bridge -p 8000:8080 \
  --env-file .env -v $(pwd)/data:/app/data xiaomi-location-bridge

# 2. 验活
curl http://localhost:8000/health

# 3. 首次登录（会等验证码就给足时间）
curl -X POST http://localhost:8000/auth/ensure \
  -H 'Content-Type: application/json' \
  -d '{"session_key":"dev","username":"你的小米账号","password":"你的密码"}'

# 4. 抓包校准（关键一步）
curl http://localhost:8000/debug/probe | python -m json.tool

# 5. 拉一次定位
curl -X POST http://localhost:8000/sync \
  -H 'Content-Type: application/json' \
  -d '{"session_key":"dev","force_locate":true}'
```

第 4 步返回的 `device_sample` 决定 `_extract_devices()` 要不要改字段名；
`code != 0` 就把 HAR 里的真实 URL 填进 `XIAOMI_EP_*` 环境变量重启。

第 5 步拿到 `{"code":0,"devices":[{...}]}` 之后，把 `custom_components/xiaomi_cloud`
丢进 HA 的 `custom_components/`，重启，添加集成填 `http://<服务器>:8000` 即可。
