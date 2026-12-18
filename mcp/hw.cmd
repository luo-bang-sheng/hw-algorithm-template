@echo off
"%~dp0..\.hwenv\Scripts\python.exe" -X utf8 "%~dp0judge.py" %*
exit /b %errorlevel%
