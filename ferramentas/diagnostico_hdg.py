"""
Diagnóstico: descobre qual forma de mudar o HDG funciona no seu avião.

Tenta 4 métodos, um de cada vez, e mostra o HDG antes e depois de cada um.
No final, devolve o HDG ao valor original (com o método que funcionou).

Requisitos (Windows, MSFS aberto e em voo):
    pip install SimConnect
"""

import math
import os
import time

from SimConnect import SimConnect, AircraftRequests, AircraftEvents
from SimConnect.EventList import Event

os.system("")
VERDE, VERMELHO, AMARELO, RESET = "\033[92m", "\033[91m", "\033[93m", "\033[0m"
ESPERA = 2.5  # segundos para o simulador aplicar cada tentativa


def graus(v):
    if v is None:
        return None
    return math.degrees(v) % 360 if abs(v) <= 2 * math.pi + 0.01 else v % 360


def diferenca(a, b):
    return abs((a - b + 180) % 360 - 180)


def ler_hdg(aq):
    try:
        bruto = aq.get("AUTOPILOT_HEADING_LOCK_DIR")
    except Exception as e:
        return None, f"erro: {e}"
    return graus(bruto), bruto


def pegar_evento(ae, sm, nome):
    """Usa o evento da lista da biblioteca; se não existir, cria na mão."""
    ev = None
    try:
        ev = ae.find(nome)
    except Exception:
        pass
    if ev is None:
        ev = Event(nome.encode(), sm)
    return ev


def main():
    print("Conectando...")
    sm = SimConnect()
    aq = AircraftRequests(sm, _time=0)  # sem cache: sempre lê valor novo
    ae = AircraftEvents(sm)
    print(f"{VERDE}Conectado.{RESET}\n")

    original, bruto = ler_hdg(aq)
    if original is None:
        print(f"{VERMELHO}Não consegui ler o HDG ({bruto}). Me mande esta saída.{RESET}")
        sm.exit()
        return
    print(f"HDG atual: {original:.0f}°   (valor bruto: {bruto!r})\n")

    def evento(nome):
        ev = pegar_evento(ae, sm, nome)
        return lambda alvo: ev(int(alvo))

    def simvar_graus(alvo):
        aq.set("AUTOPILOT_HEADING_LOCK_DIR", float(alvo))

    def simvar_radianos(alvo):
        aq.set("AUTOPILOT_HEADING_LOCK_DIR", math.radians(alvo))

    metodos = [
        ("Evento HEADING_BUG_SET", evento("HEADING_BUG_SET")),
        ("Evento AP_HEADING_BUG_SET", evento("AP_HEADING_BUG_SET")),
        ("Escrever variável (graus)", simvar_graus),
        ("Escrever variável (radianos)", simvar_radianos),
    ]

    funcionou = []
    for i, (nome, enviar) in enumerate(metodos, start=1):
        alvo = round(original + 10 * i) % 360
        antes, _ = ler_hdg(aq)
        print(f"[{i}] {nome}: mandando {alvo}° ...", end=" ", flush=True)
        try:
            enviar(alvo)
        except Exception as e:
            print(f"{VERMELHO}ERRO ao enviar: {e}{RESET}")
            continue
        time.sleep(ESPERA)
        depois, bruto = ler_hdg(aq)
        if depois is not None and diferenca(depois, alvo) < 2:
            print(f"{VERDE}FUNCIONOU{RESET} ({antes:.0f}° -> {depois:.0f}°)")
            funcionou.append((nome, enviar))
        elif depois is not None and diferenca(depois, antes) >= 1:
            print(f"{AMARELO}MUDOU, mas não para o valor certo{RESET} "
                  f"({antes:.0f}° -> {depois:.0f}°, bruto {bruto!r})")
        else:
            print(f"{VERMELHO}não mudou{RESET} (continua {depois:.0f}°)")

    print()
    if funcionou:
        print(f"{VERDE}Métodos que funcionam:{RESET} " + ", ".join(n for n, _ in funcionou))
        funcionou[0][1](round(original) % 360)
        time.sleep(ESPERA)
        final, _ = ler_hdg(aq)
        print(f"HDG devolvido para {final:.0f}° (original {original:.0f}°).")
    else:
        print(f"{VERMELHO}Nenhum método mudou o HDG.{RESET}")
        print("Provavelmente o avião usa comandos próprios. Me diga qual avião é.")

    sm.exit()


if __name__ == "__main__":
    main()
