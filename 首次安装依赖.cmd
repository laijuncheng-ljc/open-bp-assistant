@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================
echo   Open BP Assistant - 首次安装依赖
echo ========================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未检测到 Python 3.11+。
  echo 请先前往 https://www.python.org/downloads/ 下载安装 Python 3.11 或更高版本，
  echo 安装界面务必勾选底部的 "Add python.exe to PATH"。
  echo.
  echo 也可以直接去 GitHub Releases 下载免 Python 绿色版：
  echo https://github.com/laijuncheng-ljc/open-bp-assistant/releases/latest
  echo.
  pause
  exit /b 1
)

python --version
echo.
echo [1/2] 正在通过阿里云国内镜像源安装依赖 (pillow numpy pywebview)...
python -m pip install --upgrade -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com pillow numpy pywebview
if errorlevel 1 (
  echo.
  echo [提示] 阿里云镜像源失败，正在尝试清华镜像源...
  python -m pip install --upgrade -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn pillow numpy pywebview
  if errorlevel 1 (
    echo.
    echo [提示] 清华镜像源失败，正在尝试官方源...
    python -m pip install --upgrade pillow numpy pywebview
    if errorlevel 1 (
      echo.
      echo [错误] 依赖安装失败，请检查网络连接后重试。
      pause
      exit /b 1
    )
  )
)

echo.
echo [2/2] 依赖安装完成！
echo 以后直接双击「启动开源BP助手.cmd」即可启动桌面侧边栏。
echo 若桌面小窗无法打开，可改用双击 scripts\start_open_bp.cmd（网页模式）。
echo.
pause
endlocal
