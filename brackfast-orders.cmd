@echo off
rem For the console: .\brack + Tab completes this name. Runs Brackfast Orders from source, as "uv run brackfast-orders".
uv run --project "%~dp0." brackfast-orders %*
