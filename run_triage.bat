@echo off
cd /d C:\Users\EddieJohnson\projects\outlook-agent
C:\Users\EddieJohnson\AppData\Local\Programs\Python\Python312\pythonw.exe triage.py --scan --notify >> logs\scheduled.log 2>&1