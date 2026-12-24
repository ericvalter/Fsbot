"""Cria o atalho "FlightBag" na Área de Trabalho (chamado pelo "Criar atalho.bat").

O atalho aponta direto para o pythonw.exe, o Python sem janela de terminal, e por isso
nenhuma janela preta aparece. Só usa a biblioteca padrão e o PowerShell do Windows.
"""

import os
import subprocess
import sys

PASTA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

COMANDO = (
    "$ErrorActionPreference='Stop'; "
    "$d=[Environment]::GetFolderPath('Desktop'); "
    "$a=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'FlightBag.lnk')); "
    "$a.TargetPath=$env:FB_PYTHONW; "
    "$a.Arguments='\"'+(Join-Path $env:FB_PASTA 'piloto_auxiliar_msfs.py')+'\" --segundo-plano'; "
    "$a.WorkingDirectory=$env:FB_PASTA; "
    "$a.IconLocation=(Join-Path $env:FB_PASTA 'flightbag.ico'); "
    "$a.WindowStyle=1; $a.Save()"
)


def achar_pythonw():
    """Caminho do pythonw.exe deste mesmo Python, ou None."""
    pasta = os.path.dirname(sys.executable)
    if "windowsapps" in pasta.lower():      # Python da Microsoft Store: só abre pelo apelido
        pasta = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps")
    caminho = os.path.join(pasta, "pythonw.exe")
    return caminho if os.path.lexists(caminho) else None


def main():
    pythonw = achar_pythonw()
    if not pythonw:
        print("Não encontrei o pythonw.exe neste Python. Abra pelo FlightBag.bat.")
        return 1
    # caminhos por variável de ambiente: acentos, espaços e & não atrapalham o comando
    ambiente = dict(os.environ, FB_PYTHONW=pythonw, FB_PASTA=PASTA)
    try:
        ok = subprocess.run(["powershell", "-NoProfile", "-Command", COMANDO], env=ambiente).returncode == 0
    except OSError as ex:
        print(ex)
        ok = False
    print("Pronto: ícone FlightBag criado na Área de Trabalho." if ok
          else "Não consegui criar o atalho. Abra pelo FlightBag.bat.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
