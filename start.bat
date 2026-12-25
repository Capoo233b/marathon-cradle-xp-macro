@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PY_CMD="
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import tkinter" >nul 2>&1
    if !errorlevel! equ 0 (
        set "PY_CMD=.venv\Scripts\python.exe"
        goto :found
    )
)
for /f "delims=" %%I in ('where python 2^>nul') do (
    "%%I" -c "import tkinter" >nul 2>&1
    if !errorlevel! equ 0 (
        set "PY_CMD=%%I"
        goto :found
    )
)

for /d %%D in ("%LOCALAPPDATA%\Python\pythoncore-*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" -c "import tkinter" >nul 2>&1
        if !errorlevel! equ 0 (
            set "PY_CMD=%%D\python.exe"
            goto :found
        )
    )
)

where py >nul 2>&1
if %errorlevel% equ 0 (
    py -c "import tkinter" >nul 2>&1
    if %errorlevel% equ 0 (
        set "PY_CMD=py"
        goto :found
    )
)

echo [错误] 未找到可用的 Python（需包含 tkinter）。请安装 Python 3.10+ 后重试。
pause
exit /b 1

:found
echo 正在启动马拉松武器转摇篮经验自动化助手...
"%PY_CMD%" "%~dp0app.py"
if %errorlevel% neq 0 (
    echo.
    echo 程序异常退出，错误码: %errorlevel%
    pause
)
