@Echo Off
python -m pip install -e "%~dp0." %*
exit /b %errorlevel%
