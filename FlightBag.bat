@echo off
rem Abre o FlightBag em segundo plano, sem VS Code. Esta janela some assim que ele abre.
rem   FlightBag.bat atalho   cria o icone na Area de Trabalho
rem   FlightBag.bat janela   abre mostrando a janela preta (para investigar problemas)
rem Mensagens sem acento de proposito: o cmd do Windows pode mostrar acentos errados.
setlocal
title FlightBag
cd /d "%~dp0"

rem PY = primeiro Python que ja tem o SimConnect; ACHOU = primeiro Python que funciona
set "PY="
set "ACHOU="
call :testar ".venv\Scripts\python.exe" ".venv\Scripts\pythonw.exe"
call :testar "venv\Scripts\python.exe" "venv\Scripts\pythonw.exe"
call :testar "py" "pyw"
call :testar "python" "pythonw"

if not defined ACHOU goto sem_python
if not defined PY goto instalar

:abrir
if /i "%~1"=="atalho" goto atalho
if /i "%~1"=="janela" goto janela
rem Sem o Python sem janela (pythonw), abre do jeito antigo
"%PYW%" -c "import sys" >nul 2>nul
if errorlevel 1 goto janela
start "" "%PYW%" piloto_auxiliar_msfs.py --segundo-plano
exit /b 0

:janela
"%PY%" piloto_auxiliar_msfs.py
if errorlevel 1 goto erro
exit /b 0

:atalho
"%PY%" ferramentas\criar_atalho.py
pause
exit /b 0

:instalar
echo Falta o pacote SimConnect neste Python. Instalando...
"%ACHOU%" -m pip install SimConnect
if errorlevel 1 goto erro
set "PY=%ACHOU%"
set "PYW=%ACHOUW%"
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
if not defined ACHOU set "ACHOUW=%~2"
if not defined ACHOU set "ACHOU=%~1"
%1 -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('SimConnect') is None)" >nul 2>nul
if errorlevel 1 goto :eof
set "PY=%~1"
set "PYW=%~2"
goto :eof
