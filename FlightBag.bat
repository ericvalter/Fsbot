@echo off
rem Abre o FlightBag com dois cliques, sem VS Code.
rem Mensagens sem acento de proposito: o cmd do Windows pode mostrar acentos errados.
setlocal
title FlightBag
cd /d "%~dp0"

rem PY = primeiro Python que ja tem o SimConnect; ACHOU = primeiro Python que funciona
set "PY="
set "ACHOU="
call :testar ".venv\Scripts\python.exe"
call :testar "venv\Scripts\python.exe"
call :testar "py"
call :testar "python"

if not defined ACHOU goto sem_python
if not defined PY goto instalar

:abrir
rem Ja esta aberto? So mostra a interface, sem abrir um segundo programa.
"%PY%" -c "import socket; socket.create_connection(('127.0.0.1', 8765), 1)" >nul 2>nul
if not errorlevel 1 (
    start "" "http://localhost:8765/"
    exit /b 0
)
echo Abrindo o FlightBag. Deixe esta janela aberta durante o voo (pode minimizar).
echo Para encerrar: Ctrl+C aqui. A simulacao volta para 1x.
echo.
"%PY%" piloto_auxiliar_msfs.py
if errorlevel 1 goto erro
exit /b 0

:instalar
echo Falta o pacote SimConnect neste Python. Instalando...
"%ACHOU%" -m pip install SimConnect
if errorlevel 1 goto erro
set "PY=%ACHOU%"
goto abrir

:sem_python
echo Nao encontrei o Python neste computador.
echo Instale em https://www.python.org/downloads/ e marque "Add python.exe to PATH".
pause
exit /b 1

:erro
echo.
echo O FlightBag parou com erro. A mensagem acima diz o motivo.
pause
exit /b 1

:testar
if defined PY goto :eof
%1 -c "import sys" >nul 2>nul
if errorlevel 1 goto :eof
if not defined ACHOU set "ACHOU=%~1"
%1 -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('SimConnect') is None)" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
goto :eof
