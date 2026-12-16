"""
Teste de conexão com o Microsoft Flight Simulator (2020/2024).

NÃO altera nada no simulador: só conecta e mostra os dados lidos,
para conferir se tudo funciona antes de usar o acelerador.

Requisitos (Windows, com o MSFS aberto e já em voo, fora do menu):
    pip install SimConnect
"""

import math
import time

try:
    from SimConnect import SimConnect, AircraftRequests
except ImportError:
    print("ERRO: biblioteca não instalada. Rode:  pip install SimConnect")
    raise SystemExit(1)


def conectar():
    print("1) Conectando ao simulador...")
    try:
        sm = SimConnect()
    except Exception as e:
        print(f"   FALHOU: {e}")
        print("   Confira se o MSFS está aberto e se você já está no avião (não no menu).")
        raise SystemExit(1)
    print("   OK, conectado.")
    return sm


def ler(aq, nome):
    """Lê uma variável e devolve (valor, erro)."""
    try:
        valor = aq.get(nome)
        if valor is None:
            return None, "sem valor (None)"
        return valor, None
    except Exception as e:
        return None, str(e)


def ler_indexada(aq, nome, indice):
    """Lê variáveis com índice, como NAV_OBS:1 (rádio NAV1)."""
    try:
        req = aq.find(f"{nome}:index")
        req.setIndex(indice)
        valor = req.value
        if valor is None:
            return None, "sem valor (None)"
        return valor, None
    except Exception as e:
        return None, str(e)


def graus(v):
    """Algumas variáveis vêm em radianos; se o valor for pequeno, converte."""
    if v is None:
        return None
    return math.degrees(v) % 360 if abs(v) <= 2 * math.pi + 0.01 else v % 360


def ler_crs(aq):
    """CRS como o painel mostra: do GPS quando ele comanda, senão do NAV1."""
    gps_comanda, _ = ler(aq, "GPS_DRIVES_NAV1")
    if gps_comanda:
        valor, _ = ler(aq, "GPS_WP_DESIRED_TRACK")
        return valor, "GPS"
    valor, _ = ler_indexada(aq, "NAV_OBS", 1)
    return valor, "NAV1"


def teste_unico(aq):
    print("\n2) Lendo cada variável uma vez (valores brutos, sem conversão):")
    variaveis = [
        "TITLE",
        "SIMULATION_RATE",
        "PLANE_ALTITUDE",
        "AIRSPEED_INDICATED",
        "VERTICAL_SPEED",
        "PLANE_BANK_DEGREES",
        "PLANE_PITCH_DEGREES",
        "AUTOPILOT_MASTER",
        "SIM_ON_GROUND",
    ]
    falhas = 0
    for nome in variaveis:
        valor, erro = ler(aq, nome)
        if erro:
            falhas += 1
            print(f"   [X] {nome:<22} -> {erro}")
        else:
            print(f"   [OK] {nome:<21} -> {valor!r}")
    for nome, indice in [("NAV_OBS", 1), ("NAV_OBS", 2)]:
        valor, erro = ler_indexada(aq, nome, indice)
        rotulo = f"{nome}:{indice} (CRS)"
        if erro:
            falhas += 1
            print(f"   [X] {rotulo:<22} -> {erro}")
        else:
            print(f"   [OK] {rotulo:<21} -> {valor!r}")
    for nome in ["GPS_DRIVES_NAV1", "GPS_WP_DESIRED_TRACK", "MAGVAR",
                 "AUTOPILOT_HEADING_LOCK_DIR", "PLANE_HEADING_DEGREES_MAGNETIC"]:
        valor, erro = ler(aq, nome)
        if erro:
            falhas += 1
            print(f"   [X] {nome:<22} -> {erro}")
        else:
            print(f"   [OK] {nome:<21} -> {valor!r}")
    if falhas:
        print(f"\n   {falhas} variável(is) com problema. Me mande essa saída.")
    else:
        print("\n   Todas as variáveis responderam.")


def monitor(aq):
    print("\n3) Monitor ao vivo, já convertido (Ctrl+C para sair):")
    print("   Mexa no avião e veja se os números acompanham.\n")
    print(f"   {'taxa':>5} {'alt(ft)':>8} {'IAS(kt)':>8} {'VS(fpm)':>8} "
          f"{'bank°':>6} {'pitch°':>7} {'AP':>4} {'chão':>5} "
          f"{'CRS':>5} {'fonte':>5} {'HDGbug':>6} {'proa':>5}")
    while True:
        taxa, _ = ler(aq, "SIMULATION_RATE")
        alt, _ = ler(aq, "PLANE_ALTITUDE")
        ias, _ = ler(aq, "AIRSPEED_INDICATED")
        vs, _ = ler(aq, "VERTICAL_SPEED")
        bank, _ = ler(aq, "PLANE_BANK_DEGREES")
        pitch, _ = ler(aq, "PLANE_PITCH_DEGREES")
        ap, _ = ler(aq, "AUTOPILOT_MASTER")
        chao, _ = ler(aq, "SIM_ON_GROUND")
        crs1, fonte = ler_crs(aq)
        hdg_bug, _ = ler(aq, "AUTOPILOT_HEADING_LOCK_DIR")
        proa, _ = ler(aq, "PLANE_HEADING_DEGREES_MAGNETIC")

        def f(v, conv=lambda x: x, fmt="{:.0f}"):
            return fmt.format(conv(v)) if v is not None else "-"

        print(f"   {f(taxa, fmt='{:.0f}x'):>5} "
              f"{f(alt):>8} "
              f"{f(ias):>8} "
              f"{f(vs, lambda x: x * 60):>8} "          # pés/s -> pés/min
              f"{f(bank, math.degrees, '{:.1f}'):>6} "  # rad -> graus
              f"{f(pitch, math.degrees, '{:.1f}'):>7} "
              f"{('sim' if ap else 'não') if ap is not None else '-':>4} "
              f"{('sim' if chao else 'não') if chao is not None else '-':>5} "
              f"{f(graus(crs1)):>5} {fonte:>5} "
              f"{f(graus(hdg_bug)):>6} "
              f"{f(graus(proa)):>5}")
        time.sleep(1)


def main():
    sm = conectar()
    aq = AircraftRequests(sm, _time=200)
    try:
        teste_unico(aq)
        monitor(aq)
    except KeyboardInterrupt:
        print("\nEncerrado.")
    finally:
        sm.exit()


if __name__ == "__main__":
    main()
