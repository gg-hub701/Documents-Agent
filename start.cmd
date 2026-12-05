@echo off
setlocal
pushd "%~dp0"
uv run python -m app.launcher
set "EXIT_CODE=%ERRORLEVEL%"
popd
if not "%EXIT_CODE%"=="0" (
  echo.
  echo Doc Agent failed to start. Review the error above.
  pause
)
exit /b %EXIT_CODE%
