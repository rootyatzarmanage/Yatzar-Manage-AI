@echo off
setlocal
cd /d "%~dp0"
title IFC Desk
echo IFC Desk - local comparison
where docker >nul 2>&1
if errorlevel 1 goto docker
docker info --format "{{.OSType}}" 2>nul | findstr /i linux >nul
if errorlevel 1 goto docker
if not exist ".runtime" mkdir ".runtime"
if not exist ".runtime\uv.exe" echo Getting the verified Windows Python installer...
powershell.exe -NoProfile -Command "$ErrorActionPreference='Stop'; $hash='d0215260a0df8454a670ecd50b3b39296fcf1afbc798f313914bd131f4f23cff'; $path='.runtime\uv.zip'; if(-not (Test-Path $path) -or (Get-FileHash $path).Hash -ne $hash){$ProgressPreference='SilentlyContinue'; Invoke-WebRequest -UseBasicParsing 'https://files.pythonhosted.org/packages/d9/5d/6318671be11b124618ba8df4369b846d0d30d64546cb684e2c0e7b4cc9a2/uv-0.13.16-py3-none-win_amd64.whl' -OutFile $path}; if((Get-FileHash $path).Hash -ne $hash){throw 'Installer verification failed'}; Add-Type -AssemblyName System.IO.Compression.FileSystem; $zip=[IO.Compression.ZipFile]::OpenRead((Resolve-Path $path).Path); try{[IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry('uv-0.13.16.data/scripts/uv.exe'),[IO.Path]::GetFullPath('.runtime\uv.exe'),$true)}finally{$zip.Dispose()}"
if errorlevel 1 goto failed
set "PATH=%CD%\.runtime;%PATH%"
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "UV_PROJECT_ENVIRONMENT="
set "UV_CACHE_DIR=%CD%\.runtime\uv-cache"
set "UV_PYTHON_INSTALL_DIR=%CD%\.runtime\python"
set "UV_PYTHON_BIN_DIR=%CD%\.runtime\bin"
set "UV_PYTHON_PREFERENCE=only-managed"
set "VIRTUAL_ENV="
".runtime\uv.exe" run --no-project --python 3.12 --no-config python -B desk.py start
if errorlevel 1 goto failed
exit /b 0
:docker
echo Install and start Docker Desktop in Linux container mode, then try again.
echo https://www.docker.com/products/docker-desktop/
pause
exit /b 1
:failed
echo Setup or launch stopped. Check the message above and retry.
pause
exit /b 1
