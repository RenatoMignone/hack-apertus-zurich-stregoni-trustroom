@echo off
REM Windows: double-click in Explorer. Updates to the latest main and starts OUR TrustRoom (needs Git + Docker Desktop).
cd /d "%~dp0.."
git checkout main && git pull --ff-only origin main
if not exist "src\trustroom\.env" (
  copy "src\trustroom\.env.example" "src\trustroom\.env" >nul
  echo Created src\trustroom\.env - put LLM_BASE_URL, LLM_NAME and LLM_API_KEY ^(CSCS gateway^) in it, then double-click again.
  notepad "src\trustroom\.env"
  pause
  exit /b 1
)
findstr /r "^LLM_API_KEY=.." "src\trustroom\.env" >nul || (echo src\trustroom\.env has no LLM_API_KEY - paste the team's Keera key and double-click again & notepad "src\trustroom\.env" & pause & exit /b 1)
docker info >nul 2>&1 || (echo Docker is not running - start Docker Desktop and double-click again & pause & exit /b 1)
cd starter
docker compose --profile example stop example-trustroom >nul 2>&1
docker compose -f docker-compose.yml -f ..\src\compose.trustroom.yml up -d --build banking-api banking-frontend mcp-server ocr trustroom
echo Waiting for the TrustRoom...
for /l %%i in (1,1,30) do (curl -fs http://localhost:3001/api/health >nul 2>&1 && goto ready || timeout /t 2 >nul)
:ready
REM permanent dashboard widgets (bills calendar, subscription tracker) for the demo customers
python "%~dp0scripts\setup_dashboards.py"
start http://localhost:8090
echo Open http://localhost:8090 (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) - TrustRoom - reload with Ctrl+Shift+R
pause
