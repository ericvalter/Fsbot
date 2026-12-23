@echo off
rem Rode uma vez: cria o atalho "FlightBag" na Area de Trabalho.
setlocal
set "PASTA=%~dp0"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $d=[Environment]::GetFolderPath('Desktop'); $a=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'FlightBag.lnk')); $a.TargetPath=(Join-Path $env:PASTA 'FlightBag.bat'); $a.WorkingDirectory=$env:PASTA; $a.IconLocation=(Join-Path $env:PASTA 'flightbag.ico'); $a.Save()"
if errorlevel 1 (
    echo Nao consegui criar o atalho. Abra o FlightBag.bat desta pasta com dois cliques.
) else (
    echo Pronto: atalho FlightBag criado na Area de Trabalho.
)
pause
