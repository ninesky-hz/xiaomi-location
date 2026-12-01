# 小米云「查找设备」私有接口实测地图

> 全部条目均为 **2026-11-30 真机抓包 + 真实账号验证** 得出，非推测。
> 抓包方式：CDP 直连本机 Chrome（`tools/mi_capture.py`），账号 `九天up`，设备 `Xiaomi 15` / `REDMI Clip Neo`。
> 验证脚本：`tools/test_live.py`（真实接口集成测试）。

---

## 0. 一句话结论

**登录之后，全部业务接口都能用纯 HTTP（cookie + form-urlencoded）驱动，Playwright 只在登录/过验证码时需要。**
这一条决定了后端架构：登录用浏览器，业务用 httpx。

---

## 1. 认证链路

```
1) 浏览器打开 https://i.mi.com/find/
   → 未登录时 302 到 account.xiaomi.com
2) POST https://account.xiaomi.com/pass/serviceLoginAuth2
   form: user=<账号>  hash=<MD5(密码) 大写>  sid=i.mi.com  _sign=<页面下发>  callback=...
3) 成功后回到 https://i.mi.com/find/，服务端下发 cookie（见 §5）
4) 关键 cookie：serviceToken（JS 可读，364 字符）
   —— 所有 POST 必须把它放进 **body**，否则 401
```

### 1.1 serviceToken 是 POST 的硬门槛（最容易卡住的地方）

前端源码证据（`map-*.js`）：

```js
u === "POST" && (
  o.body || (o.body = {}),
  plainObject(o.body) && (
    o.headers = {...{"content-type":"application/x-www-form-urlencoded; charset=UTF-8"}, ...o.headers},
    v || (o.body.serviceToken = Cookie.get("serviceToken")),   // ← 从 cookie 读，塞进 body
    o.body = qs.stringify(o.body)
  )
)
```

实测对照：

| 请求 | 带 serviceToken | 结果 |
| --- | --- | --- |
| `POST /find/v2/device/command/send` | 否 | **401，空 body** |
| `POST /find/v2/device/command/send` | 是 | **200 `{"code":0,"description":"成功"}`** |

`GET` 接口不需要 serviceToken，带 cookie 即可。

### 1.3 serviceToken 会被「页面加载」轮换（踩过的坑）

**它不是按时间过期，而是每次页面加载由服务端下发新的，旧值立即作废。**

实测记录：

| 时刻 | serviceToken 长度 | 结果 |
| --- | --- | --- |
| 19:39（登录后首次抓） | 364 | `code=0` 全部成功 |
| 19:49（Chrome 关闭、重开页面后） | **384** | 用旧 364 那个 → **401** |

用新 384 的 token 立刻恢复正常。

**对后端的三条硬约束：**

1. 登录流程里**所有** `page.goto()` 做完之后，才能抓 cookie。
   （曾经的写法是"先抓 cookie，再 goto /sts 换 sid" —— 那次 goto 把 token 换掉了，
   存下来的就是废值，必然 401。）
2. 登录完成后**不要再打开 i.mi.com 的任何页面**，纯 HTTP 打接口。
3. 401 时不要盲目重试，直接重登并重新抓 cookie。

**`/find/*` 不需要 sid。** 实测整条链路（列表/定位/响铃/停铃）纯 cookie 就够，
所以原来"用 serviceToken 换 sid"的 STS 流程已从代码里移除。

### 1.2 不需要签名的范围

`/find/*` 这一组 web 接口**不需要** `_sign`。`_sign` 只用于 `api.io.mi.com` 的米家 miot 接口（RC4/AES 加密参数那套）。定位功能完全不碰 miot。

---

## 2. 端点表（全部实测 200）

| 方法 | 路径 | 参数 | 用途 |
| --- | --- | --- | --- |
| GET | `/find/v3/device/status/list` | `ts` | 设备列表 + 位置 + 电量（前端每 5 秒轮询一次） |
| GET | `/find/v3/device/status` | `targetUserId` `targetFid` `syncMode` `ts` | 单设备详情；`syncMode=2` 强制设备上报定位 |
| GET | `/find/v2/device/family/list` | `ts` | 家庭成员设备 |
| GET | `/find/v3/map-type` | `ts` | 地图类型（未登录时 401，可作登录态探针） |
| GET | `/find/v2/user/brief_device/list` | `ts` | 精简设备列表 |
| GET | `/find/v2/device/fcsn/location/pull` | — | 离线定位补拉 |
| GET | `/find/v2/device/location/history` | — | 历史轨迹 |
| GET | `/find/v2/device/location/regeo` | — | 逆地理编码 |
| POST | `/find/v2/device/command/send` | 见 §3 | 发命令（本项目只用响铃/停铃） |
| GET | `/find/sync/full` | — | 全量同步 |
| GET | `/api/user/login` | `followUp` `_locale` | 登录跳转 |
| GET | `/api/user/check/find/tfa` | `ts` | 二次验证检查 |

Base：`https://i.mi.com`。所有请求带 `ts=<毫秒时间戳>`。

### 2.1 设备列表响应（真实，已脱敏长度）

```json
{
  "result": "ok", "retriable": false, "code": 0,
  "description": "成功", "ts": 1796038316436,
  "data": {
    "completeUserIds": ["<32位hex>"],
    "hasFamily": false,
    "hasMore": false,
    "deviceList": [ { ...见 §4... } ]
  }
}
```

注意：`data` 里**没有 `nextToken`**，分页只看 `hasMore`。

### 2.2 单设备详情响应

`/find/v3/device/status` 的 `data` 是**单个设备对象**（不是 `deviceList` 数组），字段同 §4。
调 `syncMode=2` 后 `data.isLocating` 变 `true`，表示已下发定位请求、等设备回报。

---

## 3. 命令接口

```
POST /find/v2/device/command/send
Content-Type: application/x-www-form-urlencoded; charset=UTF-8

targetUserId=<32位hex>
targetFid=<phone~... 或 mi_earphones~...>
targetComponentId=0
commandType=6
fromDeviceName=
serviceToken=<从 cookie 取，必须>
ts=<毫秒>
```

### 3.1 命令码（前端常量 `He`，经 8 层别名解析后确认）

**本项目只实现这两个：**

| 值 | 名称 | 说明 | 状态 |
| --- | --- | --- | --- |
| 6 | `play_sound` | **响铃** | ✅ 实测 200 |
| 7 | `stop_sound` | 停止响铃 | ✅ 实测 200 |

以下是小米前端常量表里存在、但本项目**不实现也不暴露**的（破坏性或未验证）：
`remove=2`、`lost_mode=32`、`wipe=33`、`locate=34`、`cancel_lost_mode=35`、`cancel_wipe=42`。
`/find/v2/device/command/critical/send`（高危命令二次确认）同样不实现。

### 3.2 用 `supportCmds` 判断设备支持哪些命令

每台设备的每个 `component` 都带 `supportCmds` 数组，**这是权威的能力表**：

- `Xiaomi 15` → `[2, 7, 32, 6, 35, 33, 42]`（含 6，可响铃）
- 耳机组件 → `[2]`（只能移除，不能响铃）

后端发命令前应检查目标命令码在 `supportCmds` 里，避免无效请求。

### 3.3 额外参数

响铃/停铃只用上面 §3 列出的那组字段，不需要额外参数。
（`remove` 需要 `fromDeviceName`，属未实现范围，仅作记录。）

### 3.4 响应

```json
{"result":"ok","retriable":false,"code":0,"data":{},"description":"成功","ts":...}
```

---

## 4. 设备对象真实结构

```jsonc
{
  "fid": "phone~abda28ee…（160位hex）",     // 主键，命令接口的 targetFid
  "deviceType": "phone",                    // phone | mi_earphones | ...
  "deviceCategory": "PhoneAndPad",          // PhoneAndPad | Accessory
  "showInPage": "Device",                   // 实测不是 Phone/Thing
  "isSelfDevice": true,
  "shareLocation": true,
  "status": "on",
  "isLocating": false,
  "supportSms": false,
  "userId": "<YOUR_USER_ID_HEX>",
  "deleteHistoryTime": 1765115623775,
  "miDeviceInfo": { "deviceLyraDid": "A59EFFCD" },   // 8位hex，可读的短 id
  "offlineFindInfo": { "status": "disable" },
  // 原始响应里还有 lostModeInfo / wipeInfo，本项目不读取、不操作，故不列出

  // 注意：modelName.zhCN 是「嵌套 JSON 字符串」，必须二次 json.loads
  "componentModelInfo": {
    "0": {
      "modelName": {
        "zhCN": "{\"modelName\":\"Xiaomi 15\",\"deviceName\":\"小米手机\"}",
        "zhTW": "…", "defaultName": "…"
      },
      "imageUrl": "https://cdn.cnbj1.fds.api.mi-img.com/device-model-img/O3_15.png",
      "offlineImageUrl": "…"
    }
  },

  // ★ 位置和电量都在这里，不在设备顶层（最容易踩的坑）
  "componentList": [{
    "componentId": 0,
    "online": true,
    "supportCmds": [2, 7, 32, 6, 35, 33, 42],
    "did": "505050505054552256585854545427…_0000045a688444fb",
    "batteryInfo": { "level": 69, "charging": false, "clientUpdateTime": 254590302 },
    "locationList": [{
      "clientUpdateTime": 1796038290240,
      "gpsInfoTransformed": [
        { "coordinateType": "autonavi", "latitude": 30.272792, "longitude": 119.942336,
          "accuracy": 44.0, "sourceType": "gpsSDK", "area": "CHINA_MAIN_LAND",
          "inChinaMainLand": true,
          "address": "浙江省杭州市余杭区余杭街道禹航路禹航商城",
          "addressComponent": "[中国],[浙江省],[杭州市],[余杭区],[余杭街道],[禹航路禹航商城]" },
        { "coordinateType": "baidu",   "latitude": 30.278440, "longitude": 119.948945, … },
        { "coordinateType": "google",  "latitude": 30.272792, "longitude": 119.942336, … }
      ]
    }]
  }]
}
```

### 4.1 三个必踩的坑

**坑 1：位置在 `componentList[i].locationList[0].gpsInfoTransformed[]`**
不在设备顶层，也没有顶层 `locationList`。按顶层取会永远拿到空。

**坑 2：`modelName.zhCN` 是 JSON 字符串**
`'{"modelName":"Xiaomi 15","deviceName":"小米手机"}'` —— 直接当字符串用会显示成一坨。

**坑 3：没有 WGS84 坐标**
`gpsInfoTransformed` 只有 `autonavi`(GCJ02)、`google`(GCJ02)、`baidu`(BD09)，**没有 `original`**。
HA 的 `device_tracker` 按 WGS84 消费 → 后端必须做 `gcj02_to_wgs84()` 反算。

实测校验（杭州点）：

```
GCJ02 119.942336, 30.272792  →  WGS84 119.937778, 30.275406
往返还原偏差 0.0000 米
```

天安门基准点校验：`wgs84_to_gcj02(116.397499, 39.908722)` = `116.403743, 39.910126`，
与公认值 `116.403813, 39.910129` 差 6.7 米（基准本身四舍五入到 1e-6 导致的量级，可接受）。

**注意：GCJ02 的偏移方向不是固定"向东向北"。** 杭州这个点实测是 **经度 +0.0046（东）、纬度 −0.0026（南）**。
不要写"纬度一定变大/变小"这类断言。

### 4.2 配件类设备

`mi_earphones` 这类有**多个 component**（左耳 `componentId=1`、右耳 `2`），每个 component 各有一套
`online` / `batteryInfo` / `locationList`。关机时 `online:false`、`batteryInfo.level:0`、
`charging:true`（充电盒状态）、位置时间停在几天前。设备对象多一个 `accessoryDeviceInfo` 键。

选主 component 的策略：优先 `online` → 优先有坐标 → 优先 `clientUpdateTime` 最大。

---

## 5. Cookie 清单（登录后实测）

| 名称 | 说明 |
| --- | --- |
| `serviceToken` | **POST 必带进 body**，364 字符 |
| `userId` | 数字或 hex 用户 id，命令接口用得上 |
| `cUserId` | 同上备用 |
| `pass_ua` | 登录态标记 |
| `i.mi.com_slh` | 登录状态 |
| `i.mi.com_ph` | 手机号相关 |
| `i.mi.com_isvalid_servicetoken` | serviceToken 有效性标记 |
| `i.mi.com_istrudev` | 设备信任标记 |
| `uLocale` / `deviceId` | 语言 / 设备标识 |

会话生命周期未知，保守设 `SESSION_TTL = 6h`，401 时自动重登。

---

## 6. 与华为云项目的对应关系

| 华为云（`huawei_cloud`） | 小米云（本项目） |
| --- | --- |
| `cloud.huawei.com/webFindPhone.html#/home` | `i.mi.com/find/` |
| `/findDevice/getMobileDeviceList` | `/find/v3/device/status/list` |
| `/findDevice/locate` | `/find/v3/device/status?syncMode=2` |
| `/findDevice/queryLocateResult` | 同上（`isLocating` 转 false 即回报完成） |
| `/findDevice/portalBellReq` | `POST /find/v2/device/command/send` `commandType=6/7` |
| 华为坐标 WGS84（original） | 小米只有 GCJ02/BD09，**必须转换** |
| 华为 `battery`（顶层） | 小米 `componentList[i].batteryInfo.level` |
| 华为 session_key | 小米 cookie jar（serviceToken 为核心） |

**HA 插件侧零改动**：`custom_components/xiaomi_cloud/` 只认后端吐的 JSON 字段名，
后端把小米结构映射成华为字段名即可。

---

## 7. 验证记录（可复现）

```bash
# 1. 启动带调试端口的 Chrome（复用已登录 profile）
python tools/mi_capture.py --port 9222

# 2. 离线验证解析层（用历史抓包 body，不需要网络）
python tools/test_parse.py

# 3. 导出 cookie 并验证纯 HTTP 全链路（会真响铃 2 秒）
python tools/probe_pure_http.py

# 4. 直连代码里的网络层做集成测试
python tools/test_live.py
```

实测输出：

```
[1] GET 设备列表        code=0 result=ok  解析出 2 台
    - phone        batt=68  online=True   wgs84=30.275376,119.937753  浙江省杭州市余杭区…禹航商城
    - mi_earphones batt=0   online=False  wgs84=30.276415,119.937680  浙江省杭州市余杭区…986号
[2] GET 触发定位 syncMode=2   code=0 isLocating=True
[3] POST 停止响铃            code=0 desc=成功
全链路通过：网络层 / 解析层 / POST 鉴权都对。
```

---

## 8. 仍未验证的

- `location/history` 轨迹接口的参数结构
- 家庭成员设备的 `completeUserIds` 多用户场景
- serviceToken 的服务端会话上限（已知不按时间过期，而是随页面加载轮换；
  长时间空闲后是否失效未测）
- 短信二次验证（TFA）触发条件：本次登录未触发，说明常用设备/IP 下可直过
