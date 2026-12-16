"""
Sincroniza o HDG (heading bug) com o CRS no Microsoft Flight Simulator.

- Mantém o HDG igual ao CRS (do GPS quando ele comanda, senão do NAV1).
- Se o jogador girar o HDG no simulador, o script para de mexer e
  respeita o valor escolhido.
- Quando o CRS mudar de trecho (nova perna da rota), volta a sincronizar
  (dá para desligar isso em RETOMAR_QUANDO_CRS_MUDAR).

Requisitos (Windows, MSFS aberto e em voo):
    pip install SimConnect
"""

import math
import os
import time
from collections import deque
from datetime import datetime

from SimConnect import SimConnect, AircraftRequests, AircraftEvents

# ---------------- Ajustes ----------------
INTERVALO = 0.5                 # segundos entre leituras
TOLERANCIA = 0.1                # graus: mudança no HDG que conta como ajuste do jogador
PRECISAO = 0.1                  # graus: o HDG tem que ficar no CRS arredondado
# Obs.: o knob anda de 1 em 1 grau, então HDG - CRS pode ficar até 0,5°
# (ex.: CRS 258,7° -> HDG 259°). Isso é o melhor possível com o knob.
ESPERA_APOS_ENVIO = 1.5         # segundos para o simulador aplicar o nosso ajuste
RETOMAR_QUANDO_CRS_MUDAR = True # volta ao automático quando a perna mudar
MUDANCA_DE_PERNA = 5.0          # graus de mudança no CRS que contam como nova perna
# -----------------------------------------


def ler(aq, nome):
    try:
        return aq.get(nome)
    except Exception:
        return None


def ler_indexada(aq, nome, indice):
    try:
        req = aq.find(f"{nome}:index")
        req.setIndex(indice)
        return req.value
    except Exception:
        return None


def em_graus(v):
    """Valor que já vem em graus (ex.: HDG bug = 260.0)."""
    return None if v is None else v % 360


def de_radianos(v):
    """Valor que vem em radianos (ex.: trilha do GPS, proa do avião)."""
    return None if v is None else math.degrees(v) % 360


def diferenca(a, b):
    """Menor diferença entre dois ângulos (ex.: 359° e 1° -> 2°)."""
    return abs((a - b + 180) % 360 - 180)


def erro_com_sinal(alvo, atual):
    """Quanto falta girar: positivo = direita (INC), negativo = esquerda (DEC)."""
    return (alvo - atual + 180) % 360 - 180


def girar_ate(aq, inc, dec, alvo, max_rodadas=60):
    """
    Gira o knob de HDG (INC/DEC) até chegar no alvo, conferindo a cada rodada.
    O A400M ignora HEADING_BUG_SET, mas aceita INC/DEC. O passo por clique
    não é fixo (pode acelerar), então o ajuste é feito por realimentação.
    Devolve (hdg_final, cliques_dados).
    """
    cliques = 0
    atual = em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR"))
    for _ in range(max_rodadas):
        if atual is None:
            break
        erro = erro_com_sinal(alvo, atual)
        if abs(erro) <= PRECISAO:
            break
        # longe: vários cliques; perto: um por vez para não passar do ponto
        n = 1 if abs(erro) < 5 else min(5, int(abs(erro) / 2))
        clicar = inc if erro > 0 else dec
        for _ in range(n):
            clicar()
            cliques += 1
            time.sleep(0.1)
        time.sleep(0.4)  # deixa o simulador aplicar e o cache (200 ms) expirar
        novo = em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR"))
        if novo is None:
            break
        # um único clique não melhorou (passo maior que a tolerância): para aqui
        if n == 1 and abs(erro_com_sinal(alvo, novo)) >= abs(erro):
            atual = novo
            break
        atual = novo
    return atual, cliques


def ler_crs(aq):
    if ler(aq, "GPS_DRIVES_NAV1"):
        return de_radianos(ler(aq, "GPS_WP_DESIRED_TRACK")), "GPS"
    return em_graus(ler_indexada(aq, "NAV_OBS", 1)), "NAV1"


# ---------------- Painel na tela ----------------
os.system("")  # ativa cores/ANSI no terminal do Windows
VERDE, AMARELO, VERMELHO, CINZA, NEGRITO, RESET = (
    "\033[92m", "\033[93m", "\033[91m", "\033[90m", "\033[1m", "\033[0m")

eventos = deque(maxlen=10)


def registrar(msg, cor=""):
    eventos.append(f"{CINZA}{datetime.now():%H:%M:%S}{RESET}  {cor}{msg}{RESET}")


def fmt(v, sufixo="°"):
    return f"{v:6.1f}{sufixo}" if v is not None else "   ---"


def desenhar(conectado, crs, fonte, hdg, proa, modo, ultimo_enviado,
             crs_quando_pausou, leituras):
    linhas = []
    linhas.append(f"{NEGRITO}=== Sincronizador HDG = CRS ==={RESET}   (Ctrl+C para sair)")
    linhas.append("")
    status = f"{VERDE}conectado{RESET}" if conectado else f"{VERMELHO}sem dados{RESET}"
    linhas.append(f" Simulador : {status}   leituras: {leituras}")
    linhas.append("")
    linhas.append(f"{NEGRITO} LEITURAS{RESET}")
    linhas.append(f"   CRS  ({fonte:<4}) : {fmt(crs)}")
    linhas.append(f"   HDG bug     : {fmt(hdg)}")
    linhas.append(f"   Proa atual  : {fmt(proa)}")
    dif = diferenca(hdg, crs) if hdg is not None and crs is not None else None
    # verde quando o HDG está no CRS arredondado (o melhor que o knob permite)
    no_alvo = (hdg is not None and crs is not None
               and diferenca(hdg, round(crs) % 360) <= PRECISAO)
    cor_dif = VERDE if no_alvo else AMARELO
    linhas.append(f"   HDG - CRS   : {cor_dif}{fmt(dif)}{RESET}")
    linhas.append("")
    linhas.append(f"{NEGRITO} ESTADO{RESET}")
    if modo == "auto":
        linhas.append(f"   Modo        : {VERDE}AUTOMÁTICO{RESET} (HDG segue o CRS)")
    else:
        retoma = (f"retoma quando CRS sair de {crs_quando_pausou:.0f}° ±{MUDANCA_DE_PERNA:.0f}°"
                  if RETOMAR_QUANDO_CRS_MUDAR else "não retoma sozinho")
        linhas.append(f"   Modo        : {AMARELO}MANUAL{RESET} ({retoma})")
    ult = f"{ultimo_enviado}°" if ultimo_enviado is not None else "---"
    linhas.append(f"   Último envio: {ult}")
    linhas.append("")
    linhas.append(f"{NEGRITO} EVENTOS / COMANDOS{RESET}")
    linhas.extend(f"   {e}" for e in eventos)
    if not eventos:
        linhas.append(f"   {CINZA}(nenhum ainda){RESET}")

    # volta o cursor ao topo e limpa, sem piscar a tela inteira
    print("\033[H\033[J" + "\n".join(linhas), flush=True)
# ------------------------------------------------


def main():
    sm = SimConnect()
    aq = AircraftRequests(sm, _time=200)
    ae = AircraftEvents(sm)
    hdg_inc = ae.find("HEADING_BUG_INC")
    hdg_dec = ae.find("HEADING_BUG_DEC")

    modo = "auto"
    ultimo_enviado = None   # último valor de HDG que o script mandou
    momento_envio = 0.0
    crs_quando_pausou = None
    alvo_tentado = None     # último alvo que o script tentou alcançar

    leituras = 0
    registrar("Script iniciado e conectado ao simulador.", VERDE)

    try:
        while True:
            crs, fonte = ler_crs(aq)
            hdg = em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR"))
            proa = de_radianos(ler(aq, "PLANE_HEADING_DEGREES_MAGNETIC"))
            leituras += 1

            if crs is None or hdg is None:
                desenhar(False, crs, fonte, hdg, proa, modo, ultimo_enviado,
                         crs_quando_pausou, leituras)
                time.sleep(INTERVALO)
                continue

            agora = time.time()
            assentou = agora - momento_envio > ESPERA_APOS_ENVIO

            if modo == "auto":
                # O HDG mudou para algo que não fomos nós que mandamos? Foi o jogador.
                if (ultimo_enviado is not None and assentou
                        and diferenca(hdg, ultimo_enviado) > TOLERANCIA):
                    modo = "manual"
                    crs_quando_pausou = crs
                    registrar(f"Jogador ajustou HDG para {hdg:.0f}°. "
                              f"Sincronização pausada.", AMARELO)

                elif (assentou
                      and diferenca(hdg, round(crs) % 360) > PRECISAO
                      and round(crs) % 360 != alvo_tentado):
                    alvo = round(crs) % 360
                    alvo_tentado = alvo  # não insiste no mesmo alvo se não der para chegar
                    registrar(f"Girando HDG {hdg:.0f}° -> {alvo}° "
                              f"(CRS {fonte} {crs:.1f}°)...")
                    desenhar(True, crs, fonte, hdg, proa, modo, ultimo_enviado,
                             crs_quando_pausou, leituras)
                    final, cliques = girar_ate(aq, hdg_inc, hdg_dec, alvo)
                    # guarda onde o HDG realmente parou, para não confundir
                    # o nosso ajuste com um ajuste do jogador
                    ultimo_enviado = round(final) if final is not None else alvo
                    momento_envio = time.time()
                    ok = final is not None and diferenca(final, alvo) <= PRECISAO
                    registrar(f"COMANDO INC/DEC x{cliques}: HDG agora "
                              f"{final:.0f}°" if final is not None else
                              f"COMANDO INC/DEC x{cliques}: sem leitura",
                              VERDE if ok else AMARELO)

            elif modo == "manual":
                if (RETOMAR_QUANDO_CRS_MUDAR
                        and diferenca(crs, crs_quando_pausou) > MUDANCA_DE_PERNA):
                    modo = "auto"
                    ultimo_enviado = None
                    alvo_tentado = None
                    registrar(f"Nova perna (CRS {crs:.0f}°). "
                              f"Sincronização retomada.", VERDE)

            desenhar(True, crs, fonte, hdg, proa, modo, ultimo_enviado,
                     crs_quando_pausou, leituras)
            time.sleep(INTERVALO)
    except KeyboardInterrupt:
        print("\nEncerrado.")
    finally:
        sm.exit()


if __name__ == "__main__":
    main()
