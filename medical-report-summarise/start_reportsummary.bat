@echo off
REM Starts the medical-report-summarise MCP server and Flask app together, then opens the app.
REM Usage: start_reportsummary        (double-click, or run from cmd/PowerShell as .\start_reportsummary.bat)
REM
REM The web app is http://127.0.0.1:5001 . The MCP server (port 8766) is NOT a web page - it only
REM serves /mcp for the app to call, so opening http://127.0.0.1:8766 in a browser shows "Not Found".
setlocal

cd /d "%~dp0"

REM Refuse to start on top of an older instance: it would keep serving the old code, and the new
REM window would fail to bind its port without you noticing.
for %%P in (8766 5001) do (
  netstat -ano | findstr /R /C:":%%P .*LISTENING" >nul && (
    echo ERROR: port %%P is already in use - an older instance is probably still running.
    echo Close the old reportsummary windows, or end python.exe in Task Manager, then run this again.
    pause
    exit /b 1
  )
)

set MCP_TRANSPORT=streamable-http

echo Starting MCP server (mcp_server.py) on port 8766 ...
start "reportsummary-mcp" cmd /k python mcp_server.py

set /a tries=0
:wait_mcp
netstat -ano | findstr /R /C:":8766 .*LISTENING" >nul && goto mcp_up
set /a tries+=1
if %tries% geq 30 goto mcp_failed
"%SystemRoot%\System32\ping.exe" -n 2 127.0.0.1 >nul
goto wait_mcp

:mcp_failed
echo ERROR: the MCP server did not start within 30 seconds. See the reportsummary-mcp window for the error.
pause
exit /b 1

:mcp_up
echo MCP server is up. Starting Flask app (app.py) on port 5001 ...
start "reportsummary-app" cmd /k python app.py

set /a tries=0
:wait_app
netstat -ano | findstr /R /C:":5001 .*LISTENING" >nul && goto app_up
set /a tries+=1
if %tries% geq 30 goto app_failed
"%SystemRoot%\System32\ping.exe" -n 2 127.0.0.1 >nul
goto wait_app

:app_failed
echo ERROR: the Flask app did not start within 30 seconds. See the reportsummary-app window for the error.
pause
exit /b 1

:app_up
echo.
echo Both servers are running in their own windows:
echo   - reportsummary-mcp  (MCP server, port 8766 - not a web page)
echo   - reportsummary-app  (Flask app,   port 5001)
echo Opening http://127.0.0.1:5001 in your browser ...
start "" "http://127.0.0.1:5001"
endlocal
