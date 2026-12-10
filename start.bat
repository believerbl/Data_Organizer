@echo off
title Data Organizer - By Parimarjan Shukla
echo Starting Data Organizer...
if exist "D:\codes\projects\projects_py312\Scripts\python.exe" (
    "D:\codes\projects\projects_py312\Scripts\python.exe" start_app.py
) else if exist "D:\believer\codes\projects\projects_py312\Scripts\python.exe" (
    "D:\believer\codes\projects\projects_py312\Scripts\python.exe" start_app.py
) else (
    python start_app.py
)
pause
