@echo off
cd /d "%~dp0"
:loop
"C:\Users\iwana\AppData\Local\Programs\Python\Python312\python.exe" -u bot.py
echo [%date% %time%] bot exited. restarting in 5 sec...
timeout /t 5 /nobreak >nul
goto loop
