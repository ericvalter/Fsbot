"""
Acelerador automático para Microsoft Flight Simulator (2020/2024).

Mantém a simulação em 16x enquanto o avião está estável.
Se desestabilizar, cai para 2x; quando estabilizar de novo por alguns
segundos, volta a subir até 16x.

Requisitos (Windows, com o MSFS aberto e em voo):
    pip install SimConnect
"""

import math
import time

from SimConnect import SimConnect, AircraftRequests, AircraftEvents

# ---------------- Ajustes ----------------
TAXA_ALTA = 16
TAXA_SEGURA = 2
INTERVALO = 0.5               # segundos entre leituras
TEMPO_ESTAVEL_PARA_SUBIR = 5  # segundos estável antes de voltar a acelerar

# Limites para "estável" (entrar em 16x) — mais rígidos
BANK_OK = 5          # graus
PITCH_OK = 8         # graus
VS_OK = 500          # pés/min

# Limites para "instável" (cair para 2x) — mais folgados (histerese)
BANK_RUIM = 12
PITCH_RUIM = 15
VS_RUIM = 1200
# -----------------------------------------


def ler_estado(aq):
    bank = math.degrees(aq.get("PLANE_BANK_DEGREES") or 0)    # vem em radianos
    pitch = math.degrees(aq.get("PLANE_PITCH_DEGREES") or 0)  # vem em radianos
    vs = (aq.get("VERTICAL_SPEED") or 0) * 60                 # pés/s -> pés/min
    ap = bool(aq.get("AUTOPILOT_MASTER"))
    no_chao = bool(aq.get("SIM_ON_GROUND"))
    taxa = aq.get("SIMULATION_RATE") or 1
    return bank, pitch, vs, ap, no_chao, taxa


def esta_estavel(bank, pitch, vs, ap, no_chao):
    return (ap and not no_chao
            and abs(bank) < BANK_OK
            and abs(pitch) < PITCH_OK
            and abs(vs) < VS_OK)


def esta_instavel(bank, pitch, vs, ap, no_chao):
    return (not ap or no_chao
            or abs(bank) > BANK_RUIM
            or abs(pitch) > PITCH_RUIM
            or abs(vs) > VS_RUIM)


def main():
    sm = SimConnect()
    aq = AircraftRequests(sm, _time=200)
    ae = AircraftEvents(sm)
    acelerar = ae.find("SIM_RATE_INCR")   # dobra a taxa (1→2→4→8→16)
    desacelerar = ae.find("SIM_RATE_DECR")  # divide a taxa por 2

    estavel_desde = None
    print("Conectado ao simulador. Ctrl+C para sair.")

    try:
        while True:
            bank, pitch, vs, ap, chao, taxa = ler_estado(aq)

            if esta_instavel(bank, pitch, vs, ap, chao):
                estavel_desde = None
                if taxa > TAXA_SEGURA:
                    desacelerar()
                    print(f"Instável (bank {bank:.0f}°, VS {vs:.0f} fpm) -> reduzindo")
                elif taxa < TAXA_SEGURA and ap and not chao:
                    acelerar()

            elif esta_estavel(bank, pitch, vs, ap, chao):
                estavel_desde = estavel_desde or time.time()
                tempo_ok = time.time() - estavel_desde >= TEMPO_ESTAVEL_PARA_SUBIR
                if tempo_ok and taxa < TAXA_ALTA:
                    acelerar()
                    print(f"Estável -> acelerando (taxa atual {taxa:.0f}x)")
                    estavel_desde = time.time()  # sobe um degrau por vez

            # Entre os dois limites: zona de histerese, não mexe em nada.
            time.sleep(INTERVALO)
    except KeyboardInterrupt:
        print("Encerrado.")
    finally:
        sm.exit()


if __name__ == "__main__":
    main()
