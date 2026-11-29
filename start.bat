@echo off
REM Takeoff AI - start the app and share it with a free Cloudflare link (Windows)
cd /d "%~dp0"

if not exist .venv (
  echo First run: installing, this takes a few minutes...
  python -m venv .venv || (echo Python 3.10+ is not installed. Get it from python.org & pause & exit /b 1)
  call .venv\Scripts\activate
  pip install -r requirements.txt matplotlib || (pause & exit /b 1)
) else (
  call .venv\Scripts\activate
  echo Checking for new requirements...
  pip install -q -r requirements.txt
)
if not exist .env copy .env.example .env >nul

echo Starting Takeoff AI on http://localhost:8000 ...
start "Takeoff AI app" cmd /k ".venv\Scripts\activate && uvicorn app.main:app --host 127.0.0.1 --port 8000"
timeout /t 5 >nul

where cloudflared >nul 2>nul
if errorlevel 1 (
  echo.
  echo cloudflared is not installed, so the app is only on this computer: http://localhost:8000
  echo To share it, install cloudflared:  winget install --id Cloudflare.cloudflared
  echo then run start.bat again.
  start http://localhost:8000
  pause
  exit /b 0
)
echo.
echo Creating the share link - it appears below in green in about 10-30 seconds.
echo.
REM The tunnel runs in its own window; its log is read to find the share link,
REM which is shown here and saved to cloudflare-link.txt in this folder.
if exist cloudflared.log del cloudflared.log
start "Takeoff AI share link (keep open)" cloudflared tunnel --url http://localhost:8000 --logfile cloudflared.log
powershell -NoProfile -Command "$f='cloudflared.log'; $l=$null; for($i=0; $i -lt 90 -and -not $l; $i++){ Start-Sleep 1; if(Test-Path $f){ $m = Select-String -Path $f -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -Last 1; if($m){ $l = $m.Matches[0].Value } } }; if($l){ Set-Content -Path 'cloudflare-link.txt' -Value $l; Write-Host ''; Write-Host ('  SHARE LINK: ' + $l) -ForegroundColor Green; Write-Host '  (saved in cloudflare-link.txt)'; Write-Host '' } else { Write-Host 'No link yet - look in the window called Takeoff AI share link.' -ForegroundColor Yellow }"
echo Keep the two other windows open ("Takeoff AI app" and "Takeoff AI share link").
echo Closing them stops the app / the link.
pause
