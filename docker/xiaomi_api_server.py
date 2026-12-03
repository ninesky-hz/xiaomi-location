"""
小米云定位桥接服务（Home Assistant custom_components/xiaomi_cloud 的后端）

设计原则：REST 契约与 MagicStarTrace/huawei_cloud 的 huawei-location-bridge 完全一致，
HA 插件侧不需要改字段名，只换 base_url 即可。

    GET  /health
    GET  /status
    POST /auth/ensure   {session_key, username, password}
    POST /sync          {session_key, force_locate}   -> {code, message, active, devices[]}
    POST /ring          {session_key, device, action} -> {triggered, code, msg}
    POST /auth/reset
    GET  /debug/probe                                  -> 抓包校准用（暴露真实 cookie/端点响应）

devices[] 每项字段（与华为版对齐）：
    deviceId / deviceAliasName / model / name / is_shared
    latitude / longitude / accuracy / battery / ts / is_fresh

⚠ 小米端私有接口以 HAR 抓包为准。本文件里的 ENDPOINTS 是按 i.mi.com 网页版「查找设备」
的调用习惯写的模板，允许用环境变量覆盖。首次部署请访问 /debug/probe 打印真实响应，
按需改 ENDPOINTS 或环境变量。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

# playwright 是可选依赖：只有「在容器里跑浏览器登录」时才需要。
# 常规部署（cookie 注入模式）用 slim 镜像即可，不必装 1.8G 的浏览器。
# 注：本文件有 `from __future__ import annotations`，所以类型注解不会在运行时求值。
if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Browser, BrowserContext, Page

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
_LOGGER = logging.getLogger("xiaomi-bridge")

# ─────────────────────────── 可配置项 ───────────────────────────
DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA_DIR / "state.json"

API_KEY = os.getenv("API_KEY", "").strip()
HEADLESS = os.getenv("HEADLESS", "1") not in ("0", "false", "False")
LOGIN_TIMEOUT = int(os.getenv("LOGIN_TIMEOUT", "180"))
SESSION_TTL = int(os.getenv("SESSION_TTL", "0"))  # 0 = 不按时间软过期，交给 401 + 自愈重登判断

# 登录入口必须用「查找设备」页面本身，让站点自己生成带 sign/qs/callback 的登录 URL。
# 不要手写 account.xiaomi.com/pass/serviceLogin?...&_json=true —— 那是给 XHR 用的 JSON 接口，
# 直接 goto 会拿回 &&&START&&&{"code":70016,"description":"登录验证失败"} 而不是登录页。
LOGIN_URL = os.getenv("XIAOMI_LOGIN_URL", "https://i.mi.com/find/")
HOME_URL = os.getenv("XIAOMI_HOME_URL", "https://i.mi.com/")
# 实测 /find/* 不需要 sid，STS 换票流程已移除；保留常量仅供排查用
STS_URL = os.getenv("XIAOMI_STS_URL", "https://i.mi.com/sts?sid=i.mi.com&_json=true")

# 小米「查找设备」私有接口 —— 以下路径来自 i.mi.com/find 前端 bundle 静态分析
# (mcfe--micloud-web-find/static/assets/device-*.js, map-*.js)，非猜测值。
# 接口若随版本变更，用环境变量覆盖。
MI_BASE = os.getenv("XIAOMI_BASE", "https://i.mi.com")

# GET  {token?} -> {code, deviceList[], familyInfo[], nextToken, ts}
EP_DEVICE_LIST = os.getenv("XIAOMI_EP_DEVICE_LIST", MI_BASE + "/find/v3/device/status/list")
# GET  {targetUserId, targetFid, syncMode} -> 单设备详情（含最新 locationList）
EP_DEVICE_DETAIL = os.getenv("XIAOMI_EP_DEVICE_DETAIL", MI_BASE + "/find/v3/device/status")
# GET  {} -> {code, familyInfo[]}
EP_FAMILY_LIST = os.getenv("XIAOMI_EP_FAMILY_LIST", MI_BASE + "/find/v2/device/family/list")
# POST form {targetUserId, targetFid, targetComponentId, commandType, ...}
EP_COMMAND = os.getenv("XIAOMI_EP_COMMAND", MI_BASE + "/find/v2/device/command/send")
# GET  {} -> 简要设备表
EP_BRIEF_LIST = os.getenv("XIAOMI_EP_BRIEF_LIST", MI_BASE + "/find/v2/user/brief_device/list")
# GET  {} -> 离线（关机前）位置
EP_OFFLINE_PULL = os.getenv(
    "XIAOMI_EP_OFFLINE_PULL", MI_BASE + "/find/v2/device/fcsn/location/pull"
)

# 命令码：本项目只做「响铃 / 停铃」。
# 小米前端常量表里还有 remove(2) / lost_mode(32) / wipe(33) / cancel_lost_mode(35) /
# cancel_wipe(42) / locate(34)，这些属于破坏性或未验证操作，本项目不实现、不暴露。
CMD_PLAY_SOUND = 6
CMD_STOP_SOUND = 7

SYNC_MODE_NORMAL = 0
SYNC_MODE_FORCE_PUSH = 2  # 强制让设备上报一次实时位置

UA = os.getenv(
    "XIAOMI_UA",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)

RING_COOLDOWN = 30  # 秒，和插件侧一致
_LAST_USERNAME = os.getenv("XIAOMI_USERNAME", "").strip()
_LAST_PASSWORD = os.getenv("XIAOMI_PASSWORD", "")  # 容器内自愈重登用；也可运行时 POST /auth/ensure 注入
HEAL_INTERVAL = int(os.getenv("HEAL_INTERVAL", str(30 * 60)))  # 自愈巡检间隔（秒），0 = 关闭

# ---- 掉线推送（Home Assistant App）---------------------------------------
# 只走 HA 的 notify 服务，不接第三方推送通道。
NOTIFY_MIN_GAP = int(os.getenv("NOTIFY_MIN_GAP", str(30 * 60)))  # 同类告警去抖（秒）
_NOTIFY_LAST: Dict[str, float] = {}

# ---- 推送到 Home Assistant App（可选）------------------------------------
# HA_URL 用宿主机 IP（bridge 网络里的 127.0.0.1 不是 NAS 自己）：
#   HA_URL=http://192.168.1.100:8123
# HA_TOKEN 在 HA「个人资料 → 安全 → 长期访问令牌」里生成，只显示一次。
# HA_NOTIFY_SERVICE 是 notify 后面的那段，形如 mobile_app_xiaomi_15；
# 不确定就打开 GET /notify/services，它会直接列出来。
HA_URL = os.getenv("HA_URL", "").strip().rstrip("/")
HA_TOKEN = os.getenv("HA_TOKEN", "").strip()
HA_NOTIFY_SERVICE = os.getenv("HA_NOTIFY_SERVICE", "").strip().lstrip("notify.")

# 管理面板里改的推送配置落盘到这里（data 卷），优先级高于上面三个环境变量。
# 这样临时换令牌不用改 .env 也不用重建容器。
NOTIFY_CFG_FILE = DATA_DIR / "notify.json"
_NOTIFY_CFG: Dict[str, str] = {
    "ha_url": HA_URL,
    "ha_token": HA_TOKEN,
    "ha_service": HA_NOTIFY_SERVICE,
}


def _norm_cfg(key: str, value: Any) -> str:
    v = str(value or "").strip()
    if key == "ha_url":
        return v.rstrip("/")
    if key == "ha_service":
        return v.lstrip("notify.")
    return v


def _load_notify_cfg() -> None:
    """启动时把面板里存过的配置读回来，覆盖环境变量。"""
    try:
        data = json.loads(NOTIFY_CFG_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("读推送配置失败（忽略，用环境变量）: %s", e)
        return
    for k in ("ha_url", "ha_token", "ha_service"):
        v = _norm_cfg(k, data.get(k))
        if v:
            _NOTIFY_CFG[k] = v


def _save_notify_cfg() -> None:
    try:
        NOTIFY_CFG_FILE.write_text(
            json.dumps(_NOTIFY_CFG, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("保存推送配置失败: %s", e)


# ─────────────────────────── 状态 ───────────────────────────
class SessionState:
    def __init__(self) -> None:
        self.session_key: str = ""
        self.username: str = ""
        self.cookies: Dict[str, str] = {}
        self.sid: str = ""
        self.user_id: str = ""
        self.logged_in_at: float = 0.0
        self.login_in_progress: bool = False
        self.last_error: str = ""
        self.need_reauth: bool = False
        self.reason: str = ""
        self.last_ring: Dict[str, float] = {}
        self.devices_cache: List[Dict[str, Any]] = []
        self.devices_cached_at: float = 0.0
        self.family: List[Dict[str, Any]] = []

    def expired(self) -> bool:
        if SESSION_TTL <= 0:
            return False
        return (time.time() - self.logged_in_at) > SESSION_TTL

    def to_json(self) -> Dict[str, Any]:
        return {
            "session_key": self.session_key,
            "username": self.username,
            "cookies": self.cookies,
            "sid": self.sid,
            "user_id": self.user_id,
            "logged_in_at": self.logged_in_at,
        }

    def load(self, d: Dict[str, Any]) -> None:
        self.session_key = d.get("session_key", "") or ""
        self.username = d.get("username", "") or ""
        self.cookies = d.get("cookies", {}) or {}
        self.sid = d.get("sid", "") or ""
        self.user_id = d.get("user_id", "") or ""
        self.logged_in_at = d.get("logged_in_at", 0) or 0


SESS = SessionState()
_lock = asyncio.Lock()
_browser: Optional[Browser] = None
_pw = None

app = FastAPI(title="xiaomi-location-bridge", version="0.1.0")

if STATE_FILE.exists():
    try:
        SESS.load(json.loads(STATE_FILE.read_text("utf-8")))
        _LOGGER.info("已载入历史会话 user=%s", SESS.username)
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("会话文件损坏，忽略: %s", e)


def _persist() -> None:
    try:
        STATE_FILE.write_text(json.dumps(SESS.to_json(), ensure_ascii=False), "utf-8")
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("会话落盘失败: %s", e)


def _guard(session_key: str) -> None:
    if SESS.session_key and session_key and session_key != SESS.session_key:
        raise HTTPException(status_code=403, detail="session_key 不匹配")


# ─────────────────────── 登录自愈（无人值守） ───────────────────────
async def _ensure_login() -> bool:
    """保证有一个能用的登录态。有凭据就自己登，没有就标记需要人工介入。"""
    global _LAST_USERNAME, _LAST_PASSWORD
    if not (_LAST_USERNAME and _LAST_PASSWORD):
        SESS.need_reauth = True
        SESS.reason = "NO_CREDENTIALS"
        return False
    if SESS.login_in_progress:
        return False
    SESS.login_in_progress = True
    try:
        await _do_login(SESS.username or _LAST_USERNAME, _LAST_PASSWORD)
        SESS.need_reauth = False
        SESS.reason = ""
        return True
    except Exception as e:  # noqa: BLE001
        # 「页面正在跳转」这类是瞬时竞态，不是凭据问题。立刻重试一次，
        # 否则要白等一个 HEAL_INTERVAL（默认 30 分钟）才轮到下一轮。
        _msg = str(e)
        if "Execution context was destroyed" in _msg or "navigated" in _msg:
            _LOGGER.warning("登录被打断（%s），2 秒后重试一次", _msg[:70])
            try:
                await asyncio.sleep(2)
                await _do_login(SESS.username or _LAST_USERNAME, _LAST_PASSWORD)
                SESS.need_reauth = False
                SESS.reason = ""
                return True
            except Exception as e2:  # noqa: BLE001
                e = e2
        SESS.need_reauth = True
        SESS.reason = "LOGIN_FAILED"
        SESS.last_error = str(e)
        _LOGGER.error("自动登录失败: %s", e)
        return False
    finally:
        SESS.login_in_progress = False


def _ssl_ctx():
    """给 HA 的 HTTPS 请求用的 SSL 上下文。

    HA 常年在 8123 上挂自签证书（连局域网访问也是 https），而本镜像里没有它的 CA，
    默认校验必然 CERTIFICATE_VERIFY_FAILED。这里放宽校验——请求目标是局域网内的自家 HA，
    不是公网，风险可控。要严格校验就设 HA_VERIFY_TLS=1。
    """
    import ssl

    if os.getenv("HA_VERIFY_TLS", "").strip() in ("1", "true", "yes"):
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str],
               timeout: float = 15.0) -> int:
    """同步 POST 一段 JSON，返回状态码。HTTPError 也要拿到码，不能当异常吞掉。"""
    import urllib.error
    import urllib.request

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json; charset=utf-8", **headers}
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    kw = {"timeout": timeout}
    if url.lower().startswith("https://"):
        kw["context"] = _ssl_ctx()
    try:
        with urllib.request.urlopen(req, **kw) as resp:  # noqa: S310
            return resp.status
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        return e.code


def _ha_get(url: str, headers: Dict[str, str], timeout: float = 10.0) -> tuple[int, str]:
    """同步 GET，返回 (状态码, 文本)。"""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers=headers, method="GET")
    kw = {"timeout": timeout}
    if url.lower().startswith("https://"):
        kw["context"] = _ssl_ctx()
    try:
        with urllib.request.urlopen(req, **kw) as resp:  # noqa: S310
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        return e.code, e.read().decode("utf-8", "replace")


async def _notify_ha(title: str, message: str, priority: str) -> bool:
    """推送到 Home Assistant 的 notify 服务（HA App 就是这个）。

    HA 侧对应服务名一般形如 mobile_app_xiaomi_15，配 HA_NOTIFY_SERVICE 即可，
    不确定就用 GET /notify/services 让它自己列出来。
    """
    ha_url = _NOTIFY_CFG["ha_url"]
    ha_token = _NOTIFY_CFG["ha_token"]
    ha_service = _NOTIFY_CFG["ha_service"]
    if not (ha_url and ha_token and ha_service):
        return False
    url = f"{ha_url}/api/services/notify/{ha_service}"
    # App 侧要响，priority 得是 high；tag 让同一条告警在通知栏里覆盖而不是堆叠
    payload: Dict[str, Any] = {
        "title": title,
        "message": message,
        "data": {"priority": priority, "ttl": 0, "tag": "xiaomi_bridge"},
    }
    try:
        status = await asyncio.to_thread(
            _post_json, url, payload, {"Authorization": f"Bearer {ha_token}"}
        )
        if status >= 400:
            # 401/404 基本都是 token 过期或服务名写错，把 URL 打出来方便排查
            _LOGGER.warning("HA 推送返回 %s（%s）", status, url)
            return False
        _LOGGER.info("已推送 HA 告警：%s", title)
        return True
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("HA 推送失败（不影响主流程）: %s", e)
        return False


async def _notify(kind: str, title: str, message: str,
                  priority: str = "default", tags: str = "") -> None:
    """推一条告警到 HA App。推送失败绝不影响定位主流程。"""
    if not all(_NOTIFY_CFG.values()):
        return
    now = time.time()
    if kind and now - _NOTIFY_LAST.get(kind, 0) < NOTIFY_MIN_GAP:
        return
    _NOTIFY_LAST[kind] = now
    await _notify_ha(title, message, priority)


async def _selfheal_loop() -> None:
    """后台巡检：token 掉了就自己重登，不用人管。"""
    if HEAL_INTERVAL <= 0:
        _LOGGER.info("自愈巡检已关闭（HEAL_INTERVAL=0）")
        return
    await asyncio.sleep(15)  # 等 uvicorn 起完
    backoff = HEAL_INTERVAL
    broken = False  # 只在「正常 → 坏」和「坏 → 正常」这两个跳变点推送，不刷屏
    while True:
        try:
            if not SESS.cookies.get("serviceToken") or SESS.need_reauth:
                _LOGGER.warning("巡检发现登录态缺失，尝试自动重登")
                if not await _ensure_login():
                    backoff = min(backoff * 2, 6 * 3600)
                    _LOGGER.warning("自动登录没成功，%.0f 分钟后再试（reason=%s）",
                                    backoff / 60, SESS.reason)
                    if not broken:
                        broken = True
                        await _notify(
                            "login_failed",
                            "小米云桥接：自动登录失败",
                            "；".join([
                                "定位同步已中断",
                                f"原因：{SESS.reason}",
                                f"详情：{SESS.last_error or '（无）'}",
                                f"下次重试约 {backoff / 60:.0f} 分钟后",
                                "处理：手机上打开小米账号登录一次，过掉人机验证即可",
                            ]),
                            priority="high",
                            tags="warning",
                        )
                    await asyncio.sleep(backoff)
                    continue
                if broken:
                    broken = False
                    await _notify(
                        "recovered",
                        "小米云桥接：已恢复",
                        "自动登录成功，定位同步恢复正常。",
                        priority="default",
                        tags="white_check_mark",
                    )
            else:
                r = await _fetch_devices()  # 顺便探活，401 会触发 _mi_call 内部重登
                code = str((r or {}).get("code"))
                if code not in ("0", "None"):
                    _LOGGER.warning("巡检失败 code=%s，尝试重登", code)
                    ok = await _ensure_login()
                    if not ok and not broken:
                        broken = True
                        await _notify(
                            "小米云桥接：巡检失败且重登无效",
                            "；".join([
                                f"设备列表返回 code={code}",
                                "自动重登未成功",
                                f"原因：{SESS.reason}",
                                f"详情：{SESS.last_error or '（无）'}",
                                "处理：手机上打开小米账号登录一次，过掉人机验证即可",
                            ]),
                            priority="high",
                            tags="warning",
                        )
                else:
                    _LOGGER.info("巡检正常 devices=%d", len((r or {}).get("devices") or []))
                    if broken:
                        broken = False
                        await _notify(
                            "recovered", "小米云桥接：已恢复",
                            "巡检恢复正常。", priority="default", tags="white_check_mark",
                        )
            backoff = HEAL_INTERVAL
        except Exception as e:  # noqa: BLE001
            # 失败就退避，不要对着小米风控反复敲门
            backoff = min(backoff * 2, 6 * 3600)
            _LOGGER.warning("巡检异常，%.0f 分钟后再试: %s", backoff / 60, e)
            await asyncio.sleep(backoff)
            continue
        await asyncio.sleep(backoff)


class NotifyCfgReq(BaseModel):
    ha_url: str = ""
    ha_token: str = ""
    ha_service: str = ""


def _mask_token(t: str) -> str:
    if not t:
        return ""
    return (t[:6] + "…" + t[-4:]) if len(t) > 14 else "已设置"


@app.get("/notify/config")
async def notify_config_get() -> Dict[str, Any]:
    """看当前推送配置。令牌只回打码后的样子，不回明文。"""
    return {
        "ha_url": _NOTIFY_CFG["ha_url"],
        "ha_token": _mask_token(_NOTIFY_CFG["ha_token"]),
        "ha_token_set": bool(_NOTIFY_CFG["ha_token"]),
        "ha_service": _NOTIFY_CFG["ha_service"],
        "min_gap": NOTIFY_MIN_GAP,
        "ready": all(_NOTIFY_CFG.values()),
        "saved_to": str(NOTIFY_CFG_FILE),
    }


@app.post("/notify/config")
async def notify_config_set(req: NotifyCfgReq) -> Dict[str, Any]:
    """保存推送配置并立即生效。某项传空串 = 保持原值不变。"""
    changed = False
    for key, val in (("ha_url", req.ha_url),
                     ("ha_token", req.ha_token),
                     ("ha_service", req.ha_service)):
        v = _norm_cfg(key, val)
        if v and v != _NOTIFY_CFG[key]:
            _NOTIFY_CFG[key] = v
            changed = True
    if changed:
        # HA 常年在 8123 上挂自签证书，连局域网访问也是 https，
        # 而浏览器地址栏里用户看到/记住的往往是 http://。这里探一次：
        # http 打不通就试 https，能通就自动升级，省得用户来回改。
        _u = _NOTIFY_CFG["ha_url"]
        if _u.startswith("http://"):
            _https = "https://" + _u[len("http://"):]
            _ok_http = False
            try:
                _c, _ = _ha_get(_u + "/api/", {}, timeout=4)
                _ok_http = _c in (200, 401, 403)
            except Exception:  # noqa: BLE001
                _ok_http = False
            if not _ok_http:
                try:
                    _c2, _ = _ha_get(_https + "/api/", {}, timeout=4)
                    if _c2 in (200, 401, 403):
                        _NOTIFY_CFG["ha_url"] = _https
                        _LOGGER.info("HA 只认 HTTPS，地址已从 %s 升级为 %s", _u, _https)
                except Exception:  # noqa: BLE001
                    pass
        _save_notify_cfg()
        _LOGGER.info("推送配置已更新：url=%s service=%s token=%s",
                     _NOTIFY_CFG["ha_url"], _NOTIFY_CFG["ha_service"],
                     _mask_token(_NOTIFY_CFG["ha_token"]))
    return {
        "ok": True,
        "changed": changed,
        "ha_url": _NOTIFY_CFG["ha_url"],
        "ha_service": _NOTIFY_CFG["ha_service"],
        "ha_token": _mask_token(_NOTIFY_CFG["ha_token"]),
        "ready": all(_NOTIFY_CFG.values()),
    }


@app.get("/notify/services")
async def notify_services() -> Dict[str, Any]:
    """列出 HA 里所有可用的 notify 服务，省得你猜服务名。"""
    if not (_NOTIFY_CFG["ha_url"] and _NOTIFY_CFG["ha_token"]):
        return {"ok": False, "reason": "HA 地址或令牌没填"}
    url = f"{_NOTIFY_CFG['ha_url']}/api/services"
    try:
        status, body = await asyncio.to_thread(
            lambda: _ha_get(url, {"Authorization": f"Bearer {_NOTIFY_CFG['ha_token']}"})
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"连不上 HA：{e}"}
    if status >= 400:
        return {"ok": False, "status": status,
                "reason": "token 不对或 HA 不可达" if status in (401, 403) else body[:200]}
    try:
        services = json.loads(body)
    except Exception:  # noqa: BLE001
        return {"ok": False, "reason": "HA 返回的不是 JSON"}
    names = []
    for svc in services:
        if svc.get("domain") == "notify":
            for name in (svc.get("services") or {}):
                names.append(f"notify.{name}")
    return {
        "ok": True,
        "ha_url": _NOTIFY_CFG["ha_url"] or None,
        "configured": _NOTIFY_CFG["ha_service"] or None,
        "services": sorted(n for n in names if n != "notify.notify"),
    }


@app.post("/notify/test")
async def notify_test() -> Dict[str, Any]:
    """发一条测试推送，用来确认推送通道配对了。"""
    if not all(_NOTIFY_CFG.values()):
        return {"ok": False,
                "reason": "推送没配：HA 地址、令牌、服务名三项都要填"}
    _NOTIFY_LAST.pop("test", None)
    title = "小米云桥接：测试推送"
    message = "收到这条说明推送通道打通了。以后定位失效时你会收到同样的通知。"
    await _notify("test", title, message, priority="high", tags="bell")
    return {"ok": True, "ha": f"{_NOTIFY_CFG['ha_url']}/api/services/notify/{_NOTIFY_CFG['ha_service']}"}


@app.on_event("startup")
async def _on_startup() -> None:
    global _LAST_USERNAME
    _load_notify_cfg()
    _LOGGER.info(
        "启动：username=%s 有密码=%s 已载入cookie=%d heal=%ss",
        _LAST_USERNAME or SESS.username or "(空)", bool(_LAST_PASSWORD),
        len(SESS.cookies), HEAL_INTERVAL,
    )
    _LOGGER.info(
        "推送：ha=%s service=%s token=%s",
        _NOTIFY_CFG["ha_url"] or "(未配)",
        _NOTIFY_CFG["ha_service"] or "(未配)",
        _mask_token(_NOTIFY_CFG["ha_token"]) or "(未配)",
    )
    if SESS.username and not _LAST_USERNAME:
        _LAST_USERNAME = SESS.username
    elif _LAST_USERNAME and not SESS.username:
        SESS.username = _LAST_USERNAME
    asyncio.create_task(_selfheal_loop())


# ─────────────────────────── Playwright ───────────────────────────
async def _get_browser() -> Browser:
    global _browser, _pw
    if _browser is None or not _browser.is_connected():
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise RuntimeError(
                "这个镜像没装 playwright，无法在容器内登录。改用 cookie 注入："
                "本机跑 tools/export_cookies.py，再 POST 到 /auth/import。"
            ) from e
        _pw = await async_playwright().start()
        _browser = await _pw.chromium.launch(
            headless=HEADLESS,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
    return _browser


async def _new_context() -> BrowserContext:
    b = await _get_browser()
    ctx = await b.new_context(user_agent=UA, locale="zh-CN", timezone_id="Asia/Shanghai")
    if SESS.cookies:
        await ctx.add_cookies(
            [{"name": k, "value": v, "domain": ".mi.com", "path": "/"} for k, v in SESS.cookies.items()]
        )
    return ctx


async def _first_visible(page: Page, selectors: List[str], timeout: float = 1500):
    for sel in selectors:
        try:
            el = await page.wait_for_selector(sel, state="visible", timeout=timeout)
            if el:
                return el
        except Exception:  # noqa: BLE001
            continue
    return None


async def _do_login(username: str, password: str) -> None:
    """Playwright 登录小米账号，成功后把 cookie 抓进 SESS。"""
    ctx = await _new_context()
    page = await ctx.new_page()
    try:
        await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)

        # 等页面把自己重定向到真正的登录页（带 sign/qs/callback 的那串）。只看域名会误判：
        # SPA 首帧还挂在 i.mi.com 上时 URL 没变，会被当成「已登录」跳过表单，
        # 然后在取 serviceToken 时炸「登录后没拿到 serviceToken」。
        _deadline = time.time() + 20
        while time.time() < _deadline:
            try:
                if "account.xiaomi.com" in page.url:
                    break
                if await page.query_selector('input[type="password"]'):
                    break
            except Exception:  # noqa: BLE001
                # i.mi.com → account.xiaomi.com 是整页跳转，跳转窗口内 query_selector
                # 会抛 "Execution context was destroyed"。这不是错误，等下一轮再看。
                pass
            await page.wait_for_timeout(500)
        _LOGGER.info("登录页 URL=%s", page.url[:110])

        try:
            has_pwd = await page.query_selector('input[type="password"]') is not None
        except Exception:  # noqa: BLE001
            # 仍在跳转中：等它落定再看一次，落不定就按 URL 判断
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
            has_pwd = "account.xiaomi.com" in page.url
        if not has_pwd and "account.xiaomi.com" not in page.url:
            _LOGGER.info("已有登录态，跳过表单")
        else:
            user_input = await _first_visible(
                page,
                [
                    'input[name="account"]',
                    "#account",
                    'input[type="email"]',
                    'input[type="text"]',
                    'input[name="user"]',
                ],
                timeout=10000,
            )
            if user_input is None:
                try:
                    info = await page.evaluate(
                        "JSON.stringify({url:location.href.slice(0,120),"
                        "title:document.title,"
                        "hasPwd:!!document.querySelector('input[type=password]'),"
                        "inputs:[...document.querySelectorAll('input')].map(i=>i.name||i.type).slice(0,10),"
                        "body:document.body.innerText.slice(0,200).replace(/\\s+/g,' ')})"
                    )
                except Exception as e:  # noqa: BLE001
                    info = "evaluate 失败: %s" % e
                raise RuntimeError("找不到账号输入框: %s" % info)
            await user_input.fill(username)

            # 小米多为两步：账号 → 下一步 → 密码
            next_btn = await _first_visible(
                page, ['button[type="submit"]', "#btn-next", 'button:has-text("下一步")'], timeout=1500
            )
            if next_btn:
                try:
                    # 一体式表单上这个按钮是 disabled 的，默认 30 秒超时太浪费
                    await next_btn.click(timeout=800)
                except Exception:  # noqa: BLE001
                    pass

            pwd_input = await _first_visible(
                page,
                ['input[type="password"]', 'input[name="password"]', "#password"],
                timeout=10000,
            )
            if pwd_input is None:
                raise RuntimeError("找不到密码输入框")
            await pwd_input.fill(password)

            # 新版登录页是一体式表单：账号 + 密码 + 协议勾选同页，**不勾协议登录按钮是
            # disabled**，点它会一路等满 30 秒然后超时，现象就像"卡死在登录页"。
            # Ant Design 的 checkbox 要点 label 才稳，点 input 有时不触发 onChange。
            # 实测（2026-11-30）：点 label 会被 Ant Design 吃掉、checkbox 仍是未选中，
            # 提交时前端静默拦下——页面 3 分钟一动不动，日志里什么都看不到。
            # 必须点 input.ant-checkbox-input 本身，并回读 :checked 确认。
            _checked = False
            for _sel in ("input.ant-checkbox-input", ".ant-checkbox", "label.ant-checkbox-wrapper"):
                try:
                    _checked = await page.evaluate(
                        "(s) => { const e = document.querySelector(s); if (!e) return false;"
                        " e.click(); const c = document.querySelector('input.ant-checkbox-input');"
                        " return !!(c && c.checked); }",
                        _sel,
                    )
                    if _checked:
                        _LOGGER.info("已勾选协议（%s）", _sel)
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not _checked:
                _LOGGER.warning("协议没勾上，提交会被前端拦下")

            submit = await _first_visible(
                page,
                ['button[type="submit"]', "#btn-submit", 'button:has-text("登录")'],
                timeout=3000,
            )
            if submit:
                # 填完才启用，等一下再点
                try:
                    await page.wait_for_function(
                        "() => { const b = document.querySelector('button[type=submit]');"
                        " return !b || !b.disabled; }",
                        timeout=6000,
                    )
                except Exception:  # noqa: BLE001
                    pass
                await submit.click()
            else:
                await pwd_input.press("Enter")

            # 等跳回 i.mi.com
            ok = False
            deadline = time.time() + LOGIN_TIMEOUT
            while time.time() < deadline:
                await page.wait_for_timeout(1000)
                cur = page.url
                if "i.mi.com" in cur and "account.xiaomi.com" not in cur:
                    ok = True
                    break
                # 风控：验证码 / 短信 / 二次验证。命中就立刻放弃，别在循环里每秒刷一次，
                # 否则等于对着小米风控连续打点，越试越封。
                # 只认「能看见的」人机验证弹窗。
                # 早期做法是在 page.content() 里搜「验证码/captcha」字样，结果每次都误报：
                # 小米登录页内置了 miverify 组件，那些按钮一直躺在 DOM 里但 display:none，
                # 打包后的 JS 源码里也必然出现 captcha 字符串。
                if await page.evaluate(
                    "() => { const e = document.querySelector('.miverify_ok_btn');"
                    " return !!(e && (e.offsetWidth || e.offsetHeight)); }"
                ):
                    SESS.last_error = "CAPTCHA_REQUIRED: 小米弹出了人机验证"
                    _LOGGER.warning(SESS.last_error)
                    try:
                        await page.screenshot(path="/app/data/login_captcha.png")
                    except Exception:  # noqa: BLE001
                        pass
                    raise RuntimeError(SESS.last_error + " —— 需要人工登录一次后注入 cookie")
            if not ok:
                raise RuntimeError(SESS.last_error or "登录超时，未回到 i.mi.com")

        # ⚠️ 关键：serviceToken 会在「任何一次页面加载」时被服务端轮换，旧 token 立即作废。
        # 实测（2026-11-30）：364 字符的旧 token 在页面重新进入后变成 384 字符，旧值 401。
        # 因此这里必须在所有 goto 都做完之后再抓 cookie，而且登录完成后不再打开任何页面。
        # 实测结论：/find/* 全链路不需要 sid，纯 cookie 就够，所以不再走 /sts 换 sid。
        SESS.sid = ""

        cookies = await ctx.cookies()
        SESS.cookies = {
            c["name"]: c["value"] for c in cookies
            if "mi.com" in (c.get("domain") or "")
        }
        SESS.username = username
        global _LAST_USERNAME, _LAST_PASSWORD
        _LAST_USERNAME = username
        _LAST_PASSWORD = password
        SESS.logged_in_at = time.time()
        SESS.user_id = SESS.cookies.get("userId", "") or SESS.cookies.get("cUserId", "")

        if not SESS.cookies.get("serviceToken"):
            raise RuntimeError("登录后没拿到 serviceToken，POST 全都会 401")

        SESS.last_error = ""
        _LOGGER.info(
            "登录成功 user=%s token_len=%d cookies=%s",
            username, len(SESS.cookies.get("serviceToken", "")), sorted(SESS.cookies),
        )
        _persist()
    finally:
        await ctx.close()




def _api_headers(post: bool = False) -> Dict[str, str]:
    """i.mi.com 前端用 XHR + cookie 鉴权；实测不需要 _sign（签名只用于 api.io.mi.com）。"""
    h = {
        "Accept": "application/json, text/plain, */*",
        "Origin": MI_BASE,
        "Referer": MI_BASE + "/find/",
        "X-Requested-With": "XMLHttpRequest",
        "User-Agent": UA,
    }
    if post:
        # 前端统一用 form-urlencoded，并自动把 cookie 里的 serviceToken 塞进 body
        h["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    return h


async def _service_token() -> str:
    """POST 必须把 cookie 里的 serviceToken 放进 body，否则 401（实测）。"""
    if SESS.cookies.get("serviceToken"):
        return SESS.cookies["serviceToken"]
    # 兜底：从浏览器上下文再读一次（登录刚完成时可能还没同步进 SESS）
    try:
        ctx = await _new_context()
        try:
            for c in await ctx.cookies(MI_BASE):
                if c.get("name") == "serviceToken":
                    SESS.cookies["serviceToken"] = c.get("value") or ""
                    return SESS.cookies["serviceToken"]
        finally:
            await ctx.close()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _cookie_header() -> str:
    return "; ".join("%s=%s" % (k, v) for k, v in SESS.cookies.items() if v)


# 纯 HTTP 主路径：实测登录完成后所有 /find/* 接口都能用 urllib/httpx 直接打，
# 不需要每次开关浏览器上下文。Playwright 只在登录/过验证码时用。
try:
    import httpx  # type: ignore

    _HAS_HTTPX = True
except Exception:  # noqa: BLE001
    httpx = None  # type: ignore
    _HAS_HTTPX = False


async def _http_request(method: str, path: str, params: Dict[str, Any] | None = None,
                        form: Dict[str, Any] | None = None) -> tuple[int, str]:
    url = path if path.startswith("http") else MI_BASE + path
    hdrs = _api_headers(post=(method == "POST"))
    hdrs["Cookie"] = _cookie_header()
    if _HAS_HTTPX:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as cli:
            if method == "GET":
                r = await cli.get(url, params=params, headers=hdrs)
            else:
                r = await cli.post(url, data=form, headers=hdrs)
            return r.status_code, r.text
    # 兜底：urllib（标准库）
    import urllib.error
    import urllib.parse
    import urllib.request

    def _sync() -> tuple[int, str]:
        if method == "GET":
            q = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
            full = url + ("?" + q if q else "")
            req = urllib.request.Request(full, headers=hdrs)
        else:
            data = urllib.parse.urlencode({k: v for k, v in (form or {}).items() if v is not None}).encode()
            req = urllib.request.Request(url, data=data, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:  # noqa: S310
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
            return e.code, e.read().decode("utf-8", "replace")

    return await asyncio.to_thread(_sync)


async def _mi_call(method: str, path: str, params: Dict[str, Any] | None = None,
                   form: Dict[str, Any] | None = None, retry: bool = True) -> Dict[str, Any]:
    q = {k: v for k, v in (params or {}).items() if v is not None}
    q.setdefault("ts", int(time.time() * 1000))
    if SESS.sid:
        q.setdefault("sid", SESS.sid)

    status, text = await _http_request(method, path, params=q if method == "GET" else None,
                                       form=form)
    acct = SESS.username or _LAST_USERNAME
    if status == 401 and retry and acct and _LAST_PASSWORD:
        _LOGGER.warning("401，尝试重新登录")
        try:
            await _do_login(acct, _LAST_PASSWORD)
        except Exception as e:  # noqa: BLE001
            _LOGGER.error("重登失败: %s", e)
        else:
            return await _mi_call(method, path, params=params, form=form, retry=False)

    if status == 401:
        SESS.need_reauth = True
        SESS.reason = "AUTH_EXPIRED"
        return {"code": 401, "message": "HTTP 401（serviceToken 或会话失效）"}
    if status >= 400:
        return {"code": status, "message": f"HTTP {status}"}
    return _parse_jsonish(text)


async def _mi_get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    return await _mi_call("GET", path, params=params)


async def _mi_post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST 走 form-urlencoded，并自动注入 cookie 里的 serviceToken。"""
    form = {k: str(v) for k, v in payload.items() if v is not None}
    tok = await _service_token()
    if tok:
        form.setdefault("serviceToken", tok)
    if SESS.user_id:
        form.setdefault("userId", SESS.user_id)
    return await _mi_call("POST", path, form=form)


def _parse_jsonish(text: str) -> Dict[str, Any]:
    """页面里可能夹着 HTML，尽力从 <pre> 或首尾大括号里抠 JSON。"""
    import re

    t = text.strip()
    for cand in (t, re.sub(r"<[^>]+>", "", t)):
        cand = cand.strip()
        i, j = cand.find("{"), cand.rfind("}")
        if i >= 0 and j > i:
            try:
                obj = json.loads(cand[i : j + 1])
                if isinstance(obj, dict):
                    return obj
            except Exception:  # noqa: BLE001
                continue
    return {"code": -1, "message": "响应不是 JSON（可能被重定向到登录页）"}


# ─────────────────────────── 设备解析 ───────────────────────────
def _norm_bool(v: Any) -> bool:
    return bool(v) if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes")


# ── 坐标转换：GCJ02(火星) ↔ WGS84(地球) ──────────────────────────
# 实测：小米 gpsInfoTransformed 只给 autonavi/google(GCJ02) 和 baidu(BD09)，
# 极少出现 original(WGS84)。HA 的 device_tracker 按 WGS84 消费，故后端统一转成 WGS84。
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


def _out_of_china(lng: float, lat: float) -> bool:
    return not (73.66 < lng < 135.05 and 3.86 < lat < 53.55)


def _tf_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * (abs(x) ** 0.5)
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _tf_lng(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * (abs(x) ** 0.5)
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lng: float, lat: float) -> Tuple[float, float]:
    if _out_of_china(lng, lat):
        return lng, lat
    dlat = _tf_lat(lng - 105.0, lat - 35.0)
    dlng = _tf_lng(lng - 105.0, lat - 35.0)
    rad = lat / 180.0 * math.pi
    magic = math.sin(rad)
    magic = 1 - _GCJ_EE * magic * magic
    sq = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1 - _GCJ_EE)) / (magic * sq) * math.pi)
    dlng = (dlng * 180.0) / (_GCJ_A / sq * math.cos(rad) * math.pi)
    return lng + dlng, lat + dlat


def gcj02_to_wgs84(lng: float, lat: float) -> Tuple[float, float]:
    """反向迭代，5 轮已收敛到 ~1e-9 度（约 0.1 毫米）。"""
    if _out_of_china(lng, lat):
        return lng, lat
    wlng, wlat = lng, lat
    for _ in range(5):
        tlng, tlat = wgs84_to_gcj02(wlng, wlat)
        wlng += lng - tlng
        wlat += lat - tlat
    return wlng, wlat


def bd09_to_gcj02(lng: float, lat: float) -> Tuple[float, float]:
    x_pi = math.pi * 3000.0 / 180.0
    x, y = lng - 0.0065, lat - 0.006
    z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * x_pi)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * x_pi)
    return z * math.cos(theta), z * math.sin(theta)


# 坐标体系优先级：original(已是 WGS84) > google/autonavi(GCJ02) > baidu(BD09)
_COORD_PREF = ("original", "google", "autonavi", "baidu")


def _to_wgs84(lng: float, lat: float, coord_type: str) -> Tuple[float, float]:
    """任意小米坐标 → WGS84。"""
    ct = (coord_type or "").lower()
    if ct in ("original", "", "wgs84", "gps"):
        return lng, lat
    if ct == "baidu":
        lng, lat = bd09_to_gcj02(lng, lat)
        return gcj02_to_wgs84(lng, lat)
    # google / autonavi 名义上都是 GCJ02
    return gcj02_to_wgs84(lng, lat)


def _pick_coord(location: Dict[str, Any]) -> Dict[str, Any]:
    """从 gpsInfoTransformed[] 里挑一个可用坐标（已是 WGS84 的优先）。"""
    items = location.get("gpsInfoTransformed") or []
    if not isinstance(items, list):
        return {}
    by_type = {i.get("coordinateType"): i for i in items if isinstance(i, dict)}
    for t in _COORD_PREF:
        it = by_type.get(t)
        if it and it.get("latitude") and it.get("longitude"):
            return it
    for it in items:
        if isinstance(it, dict) and it.get("latitude") and it.get("longitude"):
            return it
    return {}


def _parse_model_name(raw: Dict[str, Any]) -> Tuple[str, str]:
    """从 componentModelInfo 里取 (modelName, deviceName)。

    实测 zhCN 是嵌套 JSON 字符串：
        '{"modelName":"Xiaomi 15","deviceName":"小米手机"}'
    """
    info = raw.get("componentModelInfo") or {}
    node = info.get("0") if isinstance(info, dict) else None
    if not isinstance(node, dict):
        for k in ("0", 0, "main"):
            if isinstance(info, dict) and k in info:
                node = info[k]
                break
    if not isinstance(node, dict):
        return "", ""
    names = node.get("modelName") or {}
    if not isinstance(names, dict):
        return "", ""
    for lang in ("zhCN", "defaultName", "zhTW", "enUS"):
        v = names.get(lang)
        if not v:
            continue
        if isinstance(v, dict):
            return v.get("modelName", ""), v.get("deviceName", "")
        try:
            obj = json.loads(v)
            if isinstance(obj, dict):
                return obj.get("modelName", ""), obj.get("deviceName", "")
        except Exception:
            return str(v), ""
    return "", ""


def _iter_components(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
    comps = raw.get("componentList") or []
    return [c for c in comps if isinstance(c, dict)] if isinstance(comps, list) else []


def _pick_component(raw: Dict[str, Any]) -> Dict[str, Any]:
    """选主组件：优先在线 + 有位置 + 位置最新。"""
    comps = _iter_components(raw)
    if not comps:
        return {}

    def score(c: Dict[str, Any]) -> Tuple[int, int, int]:
        locs = c.get("locationList") or []
        ts = 0
        for l in locs if isinstance(locs, list) else []:
            if isinstance(l, dict):
                ts = max(ts, int(l.get("clientUpdateTime") or 0))
        has_loc = 1 if any(
            isinstance(l, dict) and _pick_coord(l) for l in (locs if isinstance(locs, list) else [])
        ) else 0
        return (1 if c.get("online") else 0, has_loc, ts)

    return max(comps, key=score)


def _to_device(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把小米 /find/v3/device/status/list 的原始设备对象映射成华为版字段名。

    实测真实结构（2026-11-30 抓包确认）：
        {fid, userId, deviceType, deviceCategory, showInPage, isSelfDevice,
         status, shareLocation, isLocating, offlineFindInfo{status},
         miDeviceInfo{deviceLyraDid},
         componentModelInfo: {"0": {modelName: {zhCN: "<嵌套JSON字符串>"}}},
         componentList: [{componentId, online, supportCmds, did,
                          batteryInfo: {level, charging, clientUpdateTime},
                          locationList: [{clientUpdateTime,
                            gpsInfoTransformed: [{coordinateType: autonavi|google|baidu,
                                                  latitude, longitude, accuracy,
                                                  address, addressComponent}]}]}]}
    位置和电量都在 componentList 里，不是设备顶层 —— 这是最容易踩的坑。

    注：原始响应里还有 lostModeInfo / wipeInfo 等字段，本项目不读取也不操作。
    """
    dev_id = raw.get("fid") or raw.get("deviceId") or raw.get("id")
    if not dev_id:
        return None

    model_name, device_name = _parse_model_name(raw)
    comp = _pick_component(raw)

    # 位置：从主组件的 locationList 里取最新一条
    loc: Dict[str, Any] = {}
    best_ts = 0
    for c in _iter_components(raw) or [comp]:
        locs = c.get("locationList") or []
        for l in locs if isinstance(locs, list) else []:
            if not isinstance(l, dict):
                continue
            if _pick_coord(l) and int(l.get("clientUpdateTime") or 0) >= best_ts:
                best_ts = int(l.get("clientUpdateTime") or 0)
                loc = l

    coord = _pick_coord(loc)
    raw_lat = coord.get("latitude")
    raw_lng = coord.get("longitude")
    coord_type = (coord.get("coordinateType") or "").lower()
    acc = coord.get("accuracy")

    lat = lng = None
    if raw_lat is not None and raw_lng is not None:
        try:
            lng, lat = _to_wgs84(float(raw_lng), float(raw_lat), coord_type)
        except Exception:
            lng, lat = float(raw_lng), float(raw_lat)

    ts = loc.get("clientUpdateTime") or raw.get("updateTime")
    if ts and ts > 1e12:  # 毫秒 → 秒
        ts = int(ts / 1000)

    # 电量：主组件的 batteryInfo.level
    battery = None
    batt = comp.get("batteryInfo")
    if isinstance(batt, dict):
        battery = batt.get("level")
    charging = bool(batt.get("charging")) if isinstance(batt, dict) else False
    if battery is None:
        for c in _iter_components(raw):
            b = c.get("batteryInfo")
            if isinstance(b, dict) and b.get("level") is not None:
                battery = b.get("level")
                charging = bool(b.get("charging"))
                break
    if isinstance(battery, dict):
        battery = battery.get("level") or battery.get("percent")

    now = time.time()
    is_fresh = bool(ts) and (now - int(ts)) < 300

    # 短 id：优先 deviceLyraDid（8位hex，可读），否则主组件 did，最后退回 fid 尾部
    mi_info = raw.get("miDeviceInfo") or {}
    short_id = (mi_info.get("deviceLyraDid") if isinstance(mi_info, dict) else "") or ""
    if not short_id:
        short_id = str(comp.get("did") or "")[:16] or str(dev_id).split("~")[-1][:16]

    return {
        "deviceId": str(dev_id),
        "shortId": short_id,
        "userId": raw.get("userId"),
        "componentId": comp.get("componentId", 0),
        # 别名优先型号：小米的 deviceName 是「小米手机」这种通用品类名，
        # 多台同品牌设备时完全分不清；modelName 才是「Xiaomi 15」。
        "deviceAliasName": model_name or device_name,
        "name": device_name or model_name,
        "model": model_name,
        "deviceType": raw.get("deviceType") or "",
        "deviceCategory": raw.get("deviceCategory") or "",
        "showInPage": raw.get("showInPage") or "",
        "supportCmds": comp.get("supportCmds") or [],
        "online": bool(comp.get("online")),
        "is_shared": bool(raw.get("isSelfDevice") is False),
        "is_self": bool(raw.get("isSelfDevice")),
        # 下面 lat/lng 已统一转成 WGS84；coordType 保留原始体系名供排查
        "coordType": coord_type,
        "rawLatitude": float(raw_lat) if raw_lat is not None else None,
        "rawLongitude": float(raw_lng) if raw_lng is not None else None,
        "address": coord.get("address") or "",
        "addressComponent": coord.get("addressComponent") or "",
        "latitude": lat,
        "longitude": lng,
        "accuracy": float(acc) if acc is not None else None,
        "battery": int(battery) if battery is not None else None,
        "charging": charging,
        "locating": bool(raw.get("isLocating")),
        "ts": int(ts) if ts else 0,
        "is_fresh": is_fresh,
    }


def _extract_devices(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    data = payload.get("data") or payload.get("result") or payload
    candidates: List[Any] = []
    if isinstance(data, dict):
        for key in ("deviceList", "devices", "list", "hardware", "deviceInfo"):
            v = data.get(key)
            if isinstance(v, list):
                candidates = v
                break
        if not candidates and ("fid" in data or "componentList" in data or "locationList" in data):
            candidates = [data]
    elif isinstance(data, list):
        candidates = data

    out: List[Dict[str, Any]] = []
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        dev = _to_device(raw)
        if dev:
            out.append(dev)
    return out


async def _fetch_devices() -> Dict[str, Any]:
    """拉全量设备列表（自动翻页）。"""
    all_devs: List[Dict[str, Any]] = []
    token: Optional[str] = None
    payload: Dict[str, Any] = {}
    for _ in range(10):  # 最多 10 页，防御性上限
        params: Dict[str, Any] = {}
        if token:
            params["token"] = token
        payload = await _mi_get(EP_DEVICE_LIST, params)
        code = payload.get("code")
        if code not in (0, "0", None):
            return {
                "code": int(code) if str(code).isdigit() else -1,
                "message": payload.get("message", ""),
                "need_reauth": code in (990, "990", 401, "401"),
                "devices": [],
            }
        all_devs.extend(_extract_devices(payload))
        token = (payload.get("data") or payload).get("nextToken") or payload.get("nextToken")
        if not token:
            break

    if all_devs:
        SESS.devices_cache = all_devs
        SESS.devices_cached_at = time.time()
        try:
            SESS.family = (payload.get("data") or payload).get("familyInfo") or []
        except Exception:  # noqa: BLE001
            pass
    return {"code": 0, "active": bool(all_devs), "devices": all_devs, "raw": payload}


async def _force_locate(device_id: str, user_id: Optional[Any] = None) -> None:
    """触发一次实时定位：GET /find/v3/device/status?syncMode=2 让设备强制上报。"""
    try:
        owner = user_id
        if owner is None:
            for d in SESS.devices_cache:
                if d.get("deviceId") == str(device_id):
                    owner = d.get("userId")
                    break
        params = {"targetFid": device_id, "syncMode": SYNC_MODE_FORCE_PUSH}
        if owner is not None:
            params["targetUserId"] = owner
        await _mi_get(EP_DEVICE_DETAIL, params)
        for _ in range(10):
            await asyncio.sleep(2)
            r = await _mi_get(EP_DEVICE_DETAIL, dict(params, syncMode=SYNC_MODE_NORMAL))
            d = _extract_devices(r)
            if d and d[0].get("is_fresh"):
                break
    except Exception as e:  # noqa: BLE001
        _LOGGER.debug("触发定位失败（可忽略）: %s", e)


# ─────────────────────────── API ───────────────────────────
class EnsureReq(BaseModel):
    session_key: str = ""
    username: str = ""
    password: str = ""


class SyncReq(BaseModel):
    session_key: str = ""
    force_locate: bool = False
    device: str = ""


class RingReq(BaseModel):
    session_key: str = ""
    device: str = ""
    action: str = "start"


class ImportReq(BaseModel):
    session_key: str = ""
    user_id: str = ""
    # 接受 {"name": "value"} 或 [{"name": ..., "value": ...}]
    cookies: Any = None


_ADMIN_HTML = Path(__file__).resolve().parent / "admin.html"


@app.get("/", response_class=HTMLResponse)
async def admin_page() -> HTMLResponse:
    """管理面板（单文件，不依赖模板引擎）。"""
    try:
        return HTMLResponse(_ADMIN_HTML.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return HTMLResponse(
            "<h1>管理页面没随镜像打进去</h1>"
            "<p>检查 Dockerfile 是否 COPY 了 admin.html。API 本身仍然可用："
            '<a href="/docs">/docs</a></p>',
            status_code=200,
        )


@app.get("/health")
async def health():
    return {"status": "ok", "version": app.version, "vendor": "xiaomi"}


@app.get("/status")
async def status():
    return {
        "logged_in": bool(SESS.cookies) and not SESS.expired(),
        "username": SESS.username,
        "login_in_progress": SESS.login_in_progress,
        "session_age": int(time.time() - SESS.logged_in_at) if SESS.logged_in_at else -1,
        "last_error": SESS.last_error,
        "device_count": len(SESS.devices_cache),
    }


@app.post("/auth/ensure")
async def auth_ensure(req: EnsureReq):
    _guard(req.session_key)
    if req.session_key:
        SESS.session_key = req.session_key

    if SESS.cookies and not SESS.expired():
        return {"code": 0, "message": "already_logged_in"}

    # 没传账号密码就退回环境变量里的那对（无人值守模式）。
    # 管理面板的「重新登录」按钮走这条，浏览器里不需要存密码。
    user = req.username or _LAST_USERNAME
    pwd = req.password or _LAST_PASSWORD
    if not user or not pwd:
        return {"code": 990, "message": "缺少账号密码", "need_reauth": True, "reason": "NO_SESSION"}

    async with _lock:
        if SESS.login_in_progress:
            return {"code": 990, "message": "登录进行中", "need_reauth": True, "reason": "LOGIN_IN_PROGRESS"}
        # 关键：不在这里等浏览器登录。
        # 一轮 Playwright 要 60–120 秒，而 HA 的 config_flow 只等 5 秒，
        # 同步 await 必然超时，表现就是「添加集成一直转圈、最后没设备」。
        # 改成起后台任务，立刻把「正在登录」告诉调用方，由 /status 汇报结果。
        asyncio.create_task(_ensure_login())
        return {
            "code": 990,
            "message": "已开始登录，通常 1–2 分钟，稍后刷新即可",
            "need_reauth": True,
            "reason": "LOGIN_IN_PROGRESS",
        }


@app.post("/sync")
async def sync(req: SyncReq):
    _guard(req.session_key)

    if not SESS.cookies or SESS.expired():
        return {
            "code": 990,
            "message": "需要认证",
            "need_reauth": True,
            "reason": "NO_SESSION",
            "devices": [],
        }

    async with _lock:
        try:
            res = await _fetch_devices()
        except Exception as e:  # noqa: BLE001
            _LOGGER.error("拉取设备列表失败: %s", e)
            return {"code": -1, "message": str(e), "devices": SESS.devices_cache}

        if res["code"] != 0:
            # 401/403 视为会话失效
            if res["code"] in (401, 403, 990):
                SESS.cookies = {}
                return {"code": 990, "message": "会话失效", "need_reauth": True, "reason": "AUTH_EXPIRED", "devices": []}
            return res

        devices = res["devices"]
        if req.force_locate:
            target = req.device or (devices[0]["deviceId"] if devices else "")
            if target:
                await _force_locate(target)
                res2 = await _fetch_devices()
                if res2.get("code") == 0 and res2.get("devices"):
                    devices = res2["devices"]

        return {"code": 0, "message": "ok", "active": bool(devices), "devices": devices}


@app.post("/ring")
async def ring(req: RingReq):
    _guard(req.session_key)
    if not req.device:
        return {"triggered": False, "code": 400, "msg": "缺少 device"}

    # 按 fid / 短 id / 别名 / 型号 找设备。HA 与 curl 通常只会传人类能看懂的名字，
    # 而小米命令接口必须带真实的 targetFid 和 targetUserId，所以这里要能反查。
    def _find(needle: str) -> Optional[Dict[str, Any]]:
        n = (needle or "").strip().lower()
        if not n:
            return None
        fuzzy: Optional[Dict[str, Any]] = None
        for d in SESS.devices_cache:
            vals = [str(d.get(k) or "").lower()
                    for k in ("deviceId", "shortId", "deviceAliasName", "name", "model")]
            if n in vals:
                return d
            if fuzzy is None and any(v and (n in v or v in n) for v in vals):
                fuzzy = d
        return fuzzy

    dev = _find(req.device)
    if dev is None:
        # 缓存里没有就先拉一次设备列表
        try:
            await _fetch_devices()
        except Exception:  # noqa: BLE001
            pass
        dev = _find(req.device)
    if dev is None:
        known = [d.get("deviceAliasName") or d.get("name") for d in SESS.devices_cache]
        return {"triggered": False, "code": 404,
                "msg": "设备不在账号下（已知设备：%s）" % (", ".join(str(k) for k in known) or "无")}

    fid = str(dev.get("deviceId") or "")
    target_user = dev.get("userId")
    component_id = dev.get("componentId")
    if not target_user or not fid:
        return {"triggered": False, "code": 404, "msg": "设备缺 userId/fid，无法下发命令"}

    action = (req.action or "start").lower()
    stopping = action in ("stop", "off", "cancel")
    form: Dict[str, Any] = {
        "targetUserId": target_user,
        "targetFid": fid,
        "targetComponentId": component_id if component_id is not None else 0,
        "commandType": CMD_STOP_SOUND if stopping else CMD_PLAY_SOUND,
        "fromDeviceName": "",
    }

    try:
        r = await _mi_post(EP_COMMAND, form)
    except Exception as e:  # noqa: BLE001
        return {"triggered": False, "code": -1, "msg": str(e)}

    ok = str(r.get("code")) == "0"
    if ok:
        SESS.last_ring[fid] = time.time()
    return {
        "triggered": ok,
        "code": r.get("code", -1),
        "msg": r.get("description") or r.get("message", ""),
        "commandType": form["commandType"],
        "device": dev.get("deviceAliasName"),
    }


@app.post("/auth/reset")
async def auth_reset():
    SESS.cookies = {}
    SESS.sid = ""
    SESS.logged_in_at = 0
    SESS.last_error = ""
    SESS.need_reauth = False
    SESS.reason = ""
    _persist()
    return {"code": 0, "message": "reset"}


@app.post("/auth/import")
async def auth_import(req: ImportReq):
    """注入外部抓到的 cookie，绕过容器内的验证码死结。

    适用场景：NAS / 群晖 / fnOS 这类没有桌面的宿主机，容器里跑 Playwright
    一遇到小米的人机验证就没法交互。正确做法是在有桌面的机器上用
    `tools/export_cookies.py` 导出一次，再 POST 到这里。

    导入后会立刻打一次设备列表验证，code!=0 就当场报错，不留假成功。
    """
    if API_KEY and req.session_key and req.session_key != API_KEY:
        raise HTTPException(status_code=403, detail="bad session_key")

    cookies = req.cookies or {}
    if not cookies:
        raise HTTPException(status_code=400, detail="cookies 为空")

    # 也接受 [{name, value}, ...] 的列表形态
    if isinstance(cookies, list):
        cookies = {c.get("name"): c.get("value") for c in cookies if c.get("name")}

    keep = {k: v for k, v in cookies.items() if isinstance(v, str) and v}
    if "serviceToken" not in keep:
        raise HTTPException(status_code=400, detail="cookies 里没有 serviceToken")

    SESS.cookies = keep
    SESS.sid = ""
    SESS.user_id = req.user_id or keep.get("userId", "") or keep.get("cUserId", "")
    SESS.logged_in_at = time.time()
    SESS.last_error = ""
    SESS.need_reauth = False
    SESS.reason = ""
    _persist()

    # 立刻验证，失败就把错误带回去
    try:
        resp = await _mi_get(EP_DEVICE_LIST, {"ts": int(time.time() * 1000)})
    except Exception as e:  # noqa: BLE001
        return {"code": -1, "message": "imported but verify failed: %s" % e,
                "cookie_names": sorted(keep)}

    ok = str(resp.get("code")) == "0" or resp.get("result") == "ok"
    devs = _extract_devices(resp) if ok else []
    if not ok:
        SESS.need_reauth = True
        SESS.reason = "IMPORT_VERIFY_FAILED"
        _persist()

    _LOGGER.info("cookie 导入 %s：len=%d 验证=%s 设备=%d",
                 "成功" if ok else "失败", len(keep.get("serviceToken", "")), ok, len(devs))
    return {
        "code": 0 if ok else -2,
        "verified": ok,
        "message": "ok" if ok else "cookie 已写入但验证未通过（%s）" % resp.get("description"),
        "user_id": SESS.user_id,
        "cookie_names": sorted(keep),
        "service_token_len": len(keep.get("serviceToken", "")),
        "devices": [{"name": d.get("deviceAliasName") or d.get("name"),
                     "online": d.get("online")} for d in devs],
    }


@app.get("/auth/export")
async def auth_export(x_api_key: Optional[str] = Header(default=None)):
    """导出当前 cookie，用于备份或迁移到另一台机器。"""
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=403, detail="bad api key")
    return {
        "code": 0,
        "user_id": SESS.user_id,
        "logged_in_at": SESS.logged_in_at,
        "service_token_len": len(SESS.cookies.get("serviceToken", "")),
        "cookies": dict(SESS.cookies),
    }


@app.get("/debug/probe")
async def debug_probe(x_api_key: Optional[str] = Header(default=None)):
    """校准用：打印 cookie 名、设备列表原始响应结构、解析结果、坐标体系。"""
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=403, detail="bad api key")

    out: Dict[str, Any] = {
        "cookie_names": sorted(SESS.cookies.keys()),
        "has_service_token": "serviceToken" in SESS.cookies,
        "sid_prefix": SESS.sid[:16] + ("…" if len(SESS.sid) > 16 else ""),
        "user_id": SESS.user_id,
        "endpoints": {
            "device_list": EP_DEVICE_LIST,
            "device_detail": EP_DEVICE_DETAIL,
            "family_list": EP_FAMILY_LIST,
            "command": EP_COMMAND,
            "offline_pull": EP_OFFLINE_PULL,
        },
    }
    try:
        raw = await _mi_get(EP_DEVICE_LIST, {})
        out["device_list_code"] = raw.get("code")
        out["device_list_keys"] = list(raw.keys())
        data = raw.get("data") or raw.get("result") or raw
        if isinstance(data, dict):
            out["data_keys"] = list(data.keys())
            out["next_token"] = data.get("nextToken") or ""
            out["family"] = data.get("familyInfo")
            lst = data.get("deviceList") or data.get("devices") or []
            out["device_count"] = len(lst)
            if lst:
                first = lst[0]
                out["raw_device_keys"] = list(first.keys())
                out["raw_device_sample"] = first
                locs = first.get("locationList") or []
                if locs:
                    out["raw_location_keys"] = list(locs[0].keys())
                    gps = locs[0].get("gpsInfoTransformed") or []
                    out["coordinate_types"] = [g.get("coordinateType") for g in gps]
                    out["gps_sample"] = gps[:1]
        out["parsed"] = _extract_devices(raw)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


@app.get("/debug/ring")
async def debug_ring(
    device: str,
    stop: bool = False,
    x_api_key: Optional[str] = Header(default=None),
):
    """直接发一条响铃/停止命令，用于验证 commandType 是否被云端接受。"""
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=403, detail="bad api key")
    target_user = None
    for d in SESS.devices_cache:
        if d.get("deviceId") == device:
            target_user = d.get("userId")
            break
    form: Dict[str, Any] = {
        "targetFid": device,
        "commandType": CMD_STOP_SOUND if stop else CMD_PLAY_SOUND,
    }
    if target_user is not None:
        form["targetUserId"] = target_user
    return {"form": form, "resp": await _mi_post(EP_COMMAND, form)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
