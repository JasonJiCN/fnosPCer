# 打包为 Windows 桌面程序（PyInstaller）
# 用法： powershell -ExecutionPolicy Bypass -File .\build.ps1

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Definition
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "未找到虚拟环境，正在创建..." -ForegroundColor Yellow
    python -m venv (Join-Path $root ".venv")
    $python = Join-Path $root ".venv\Scripts\python.exe"
}

# 生成图标（窗口 / 托盘 / exe 共用）
& $python (Join-Path $root "tools\make_icon.py")
$icon = Join-Path $root "assets\app.ico"

& $python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r (Join-Path $root "requirements.txt")
& $python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple pyinstaller

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name fnosPCer `
    --icon $icon `
    --add-data "$icon;assets" `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build") `
    --specpath (Join-Path $root "build") `
    --hidden-import fnos_client.backends.webdav `
    --hidden-import fnos_client.backends.sftp `
    (Join-Path $root "main.py")

Write-Host ""
Write-Host "打包完成：$root\dist\fnosPCer\fnosPCer.exe" -ForegroundColor Green
