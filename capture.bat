@echo off
chcp 65001 >nul
title 小米云「查找设备」抓包器
cd /d "%~dp0.."

echo ============================================================
echo   小米云抓包器
echo   会弹出一个独立的 Chrome 窗口（不影响你平时的浏览器配置）
echo   在里面用你自己的账号登录 https://i.mi.com/find/
echo   脚本只记录网络请求，不读你的账号密码
echo ============================================================
echo.

python tools\mi_capture.py --port 9222
set RC=%ERRORLEVEL%

echo.
if %RC% neq 0 (
  echo [x] 退出码 %RC%
) else (
  echo [+] 完成，结果在 data\capture\ 目录
)
echo.
pause
