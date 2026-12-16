"""
Diagnóstico 2 do HDG.

1. Mostra qual avião está carregado (nome interno).
2. Testa girar o HDG "de 1 em 1 grau" (HEADING_BUG_INC / HEADING_BUG_DEC),
   que é o que o knob do painel costuma fazer.
3. Testa a variável do HDG com índice (:1), usada em alguns aviões.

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
ESPERA = 2.5


def graus(v):
    if v is None:
        return None
    return math.degrees(v) % 360 if abs(v) <= 2 * math.pi + 0.01 else v % 360


def diferenca(a, b):
    return abs((a - b + 180) % 360 - 180)


def ler(aq, nome):
    try:
        return aq.get(nome)
    except Exception as e:
        return f"erro: {e}"


def ler_indexada(aq, nome, indice):
    try:
        req = aq.find(f"{nome}:index")
        req.setIndex(indice)
        return req.value
    except Exception as e:
        return f"erro: {e}"


def hdg(aq):
    v = ler(aq, "AUTOPILOT_HEADING_LOCK_DIR")
    return graus(v) if isinstance(v, (int, float)) else None


def pegar_evento(ae, sm, nome):
    ev = None
    try:
        ev = ae.find(nome)
    except Exception:
        pass
    return ev if ev is not None else Event(nome.encode(), sm)


def resultado(antes, depois, esperado_mudar):
    if antes is None or depois is None:
        return f"{VERMELHO}não consegui ler{RESET}"
    if diferenca(antes, depois) >= 1:
        return f"{VERDE}MUDOU{RESET} ({antes:.0f}° -> {depois:.0f}°)"
    return f"{VERMELHO}não mudou{RESET} (continua {depois:.0f}°)"


def main():
    print("Conectando...")
    sm = SimConnect()
    aq = AircraftRequests(sm, _time=0)
    ae = AircraftEvents(sm)
    print(f"{VERDE}Conectado.{RESET}\n")

    print("== AVIÃO ==")
    for nome in ["TITLE", "ATC_MODEL", "ATC_TYPE"]:
        print(f"  {nome:<10}: {ler(aq, nome)!r}")

    print("\n== LEITURA DO HDG ==")
    print(f"  AUTOPILOT_HEADING_LOCK_DIR    : {ler(aq, 'AUTOPILOT_HEADING_LOCK_DIR')!r}")
    for i in (1, 2):
        print(f"  AUTOPILOT_HEADING_LOCK_DIR:{i}  : "
              f"{ler_indexada(aq, 'AUTOPILOT_HEADING_LOCK_DIR', i)!r}")
    print(f"  AUTOPILOT_MASTER              : {ler(aq, 'AUTOPILOT_MASTER')!r}")

    print("\n== TESTE: girar de 1 em 1 grau ==")
    inc = pegar_evento(ae, sm, "HEADING_BUG_INC")
    dec = pegar_evento(ae, sm, "HEADING_BUG_DEC")

    antes = hdg(aq)
    print("  [A] HEADING_BUG_INC x5 ...", end=" ", flush=True)
    for _ in range(5):
        inc()
        time.sleep(0.15)
    time.sleep(ESPERA)
    depois = hdg(aq)
    print(resultado(antes, depois, True))

    antes = hdg(aq)
    print("  [B] HEADING_BUG_DEC x5 ...", end=" ", flush=True)
    for _ in range(5):
        dec()
        time.sleep(0.15)
    time.sleep(ESPERA)
    depois = hdg(aq)
    print(resultado(antes, depois, True))

    print("\n== TESTE: variável com índice :1 ==")
    antes = hdg(aq)
    alvo = round((antes or 0) + 10) % 360
    print(f"  [C] escrever AUTOPILOT_HEADING_LOCK_DIR:1 = {alvo}° ...", end=" ", flush=True)
    try:
        req = aq.find("AUTOPILOT_HEADING_LOCK_DIR:index")
        req.setIndex(1)
        req.value = float(alvo)
        time.sleep(ESPERA)
        print(resultado(antes, hdg(aq), True))
    except Exception as e:
        print(f"{VERMELHO}ERRO: {e}{RESET}")

    print("\nMe mande toda esta saída.")
    sm.exit()


if __name__ == "__main__":
    main()
