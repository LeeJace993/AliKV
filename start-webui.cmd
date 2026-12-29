@echo off
cd /d "%~dp0"
python -X utf8 ali_bench.py webui --port 8310 --open %*
if errorlevel 1 pause
