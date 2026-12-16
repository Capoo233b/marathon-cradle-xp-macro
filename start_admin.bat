@echo off
chcp 65001 >nul
:: 如果《失落星船：马拉松》以管理员权限运行，普通权限脚本的键鼠输入会被 Windows UIPI 拦截。
:: 双击此文件将以管理员权限启动脚本。
powershell -NoProfile -Command "Start-Process -FilePath '%~dp0start.bat' -Verb RunAs"
