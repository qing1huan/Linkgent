@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "LG_ROOT=%~dp0"
where py.exe >nul 2>nul
if not errorlevel 1 (
    py -3 -I -c "import sqlite3,sys;sys.exit(sys.version_info < (3,11))" >nul 2>nul
    if not errorlevel 1 goto run_py
)
for /f "delims=" %%P in ('where python.exe 2^>nul ^| findstr /i /v /c:"WindowsApps"') do (
    "%%P" -I -c "import sqlite3,sys;sys.exit(sys.version_info < (3,11))" >nul 2>nul
    if not errorlevel 1 (
        set "LG_PYTHON=%%P"
        goto run_python
    )
)
set "LG_TARGET=x86_64-pc-windows-msvc"
set "LG_UV_HASH=297b3881fe1adfb922becc2c1613202abb41dc83ea5ff43d472aa087ca1f8683"
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" goto arm
if /i "%PROCESSOR_ARCHITEW6432%"=="ARM64" goto arm
goto bootstrap
:arm
set "LG_TARGET=aarch64-pc-windows-msvc"
set "LG_UV_HASH=f223bcd3fa010174ffeeb885cc1d5334bb81388640c65baa5b8b42b47017337e"
:bootstrap
set "LG_RUNTIME=%LOCALAPPDATA%\Linkgent\runtime"
set "LG_UV=%LG_RUNTIME%\uv-0.13.10-%LG_TARGET%.exe"
if /i "%~1"=="--stop" if not exist "%LG_UV%" goto stop_no_runtime
if not exist "%LG_RUNTIME%" mkdir "%LG_RUNTIME%"
if exist "%LG_UV%" goto managed
echo Preparing Linkgent's private Python runtime (first launch only)... 1>&2
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $d=Join-Path $env:LG_RUNTIME ([Guid]::NewGuid().ToString()); New-Item -ItemType Directory $d | Out-Null; try { $z=Join-Path $d 'uv.zip'; Invoke-WebRequest -UseBasicParsing ('https://github.com/astral-sh/uv/releases/download/0.13.10/uv-'+$env:LG_TARGET+'.zip') -OutFile $z; $hash=[Security.Cryptography.SHA256]::Create(); $file=[IO.File]::OpenRead($z); try { $digest=[BitConverter]::ToString($hash.ComputeHash($file)).Replace('-','') } finally { $file.Dispose(); $hash.Dispose() }; if ($digest -ne $env:LG_UV_HASH) {throw 'Runtime checksum mismatch'}; Add-Type -AssemblyName System.IO.Compression.FileSystem; [IO.Compression.ZipFile]::ExtractToDirectory($z,$d); $u=Get-ChildItem $d -Recurse -Filter uv.exe | Select-Object -First 1; Move-Item -LiteralPath $u.FullName -Destination $env:LG_UV } finally {Remove-Item -LiteralPath $d -Recurse -Force}"
if errorlevel 1 goto failed
:managed
set "UV_PYTHON_INSTALL_DIR=%LG_RUNTIME%\python"
set "UV_CACHE_DIR=%LG_RUNTIME%\cache"
set "UV_NO_CONFIG=1"
"%LG_UV%" python find --managed-python 3.12 >nul 2>nul
if not errorlevel 1 goto run_managed
if /i "%~1"=="--stop" goto stop_no_runtime
"%LG_UV%" python install --no-bin --no-registry 3.12
if errorlevel 1 goto failed
:run_managed
"%LG_UV%" run --offline --no-project --no-sync --managed-python --python 3.12 -- python -I "%LG_ROOT%linkgent\entry.py" studio %*
if errorlevel 1 goto failed
exit /b 0
:run_python
"%LG_PYTHON%" -I "%LG_ROOT%linkgent\entry.py" studio %*
if errorlevel 1 goto failed
exit /b 0
:run_py
py -3 -I "%LG_ROOT%linkgent\entry.py" studio %*
if errorlevel 1 goto failed
exit /b 0
:stop_no_runtime
echo Could not find the local Python runtime used by Linkgent.
pause
exit /b 1
:failed
echo Could not start Linkgent. Check the message above or install Python 3.11+ and reopen.
pause
exit /b 1
