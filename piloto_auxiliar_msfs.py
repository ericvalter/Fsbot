"""
Piloto auxiliar para o Microsoft Flight Simulator (testado no A400M).

Faz duas coisas ao mesmo tempo:

1. HDG = CRS
   - Gira o knob de HDG (HEADING_BUG_INC/DEC) até ficar igual ao CRS
     (do GPS quando ele comanda, senão do NAV1).
   - Se o jogador mexer no HDG, para de sincronizar e respeita o valor.
     Volta a sincronizar quando o CRS muda de perna.

2. Aceleração com estabilidade
   - Avião estável por alguns segundos -> sobe a simulação até 16x.
   - Avião instável (mudando rápido, ou balançando de um lado para o outro) -> desce direto para 1x.
   - Antes de uma curva grande no HDG, desce para 2x primeiro e só depois gira.

3. Chegada: a 30 NM do destino final, desce para 1x, abre o menu do
   simulador (ESC, que também pausa) e para de acelerar.

4. ESC: quando você aperta ESC (menu do simulador), desce para 1x e para
   de acelerar. Para voltar a acelerar, aperte P.

5. Pausa da aceleração (ex.: para responder o ATC)
   - Tecla P no terminal (ou Ctrl+Shift+P com o simulador em foco, se a
     biblioteca "keyboard" estiver instalada) congela a aceleração: o
     programa não sobe nem desce a taxa (nem em alarmes ou ao desconectar);
     ela fica como você deixar.
   - Apertando de novo, volta ao normal e sobe até 16x quando estiver estável.
   - O HDG continua sendo sincronizado durante a pausa.

6. ATC (MSFS 2024): lê a janela do ATC e, quando ela espera uma resposta,
   aperta Enter (atc_msfs.py). Pedidos (altitude, pouso...) continuam com você.

7. Altitude e QNH (altitude_qnh.py): a tela troca a altitude selecionada no piloto
   automático e a pressão do altímetro, na hora ou depois de passar por um ponto.

   Na rota do SimBrief (edicao_rota.py) dá para mudar a altitude de cada ponto e acrescentar
   pontos, inclusive os das cartas de aproximação (pontos_msfs.py). Com a chave "Ajustar a
   altitude em cada ponto" ligada, o seletor recebe a altitude do próximo ponto a cada passagem.

8. Piloto automático desligou em voo: alarme, 1x e PAUSA o simulador (AP_PAUSAR; chave
   na tela Voo). Não pausa perto do destino nem perto do chão, para não atrapalhar o pouso.

Requisitos (Windows, MSFS aberto e em voo):
    pip install SimConnect
"""

import math
import os
import time
from collections import deque
from datetime import datetime
import json
import re
import sys
import threading

# ---------------- Segundo plano (aberto pelo atalho, sem a janela preta) ----------------
SEM_JANELA = "--segundo-plano" in sys.argv or sys.stdout is None
VERSAO = "02/01-g · subir e descer sozinho vale ao ligar no meio do voo"     # aparece na tela Voo: confere se a versão nova está rodando
ARQUIVO_REGISTRO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flightbag.log")


class RegistroEmArquivo:
    """Recebe o que iria para o terminal. Para de gravar em LIMITE letras, para não crescer
    sem fim num voo longo. Falha de disco nunca derruba o programa."""
    LIMITE = 1_000_000

    def __init__(self, caminho):
        self.escrito = 0
        try:
            # acrescenta (abrir o atalho duas vezes não apaga o registro do voo); recomeça se cresceu
            cheio = os.path.exists(caminho) and os.path.getsize(caminho) > self.LIMITE
            self.arquivo = open(caminho, "w" if cheio else "a", encoding="utf-8", buffering=1)
            self.arquivo.write(f"\n==== {datetime.now():%d/%m/%Y %H:%M:%S} ====\n")
        except OSError:
            self.arquivo = None

    def write(self, texto):
        if self.arquivo is not None and self.escrito < self.LIMITE:
            self.escrito += len(texto)
            try:
                self.arquivo.write(texto)
            except (OSError, ValueError):
                pass
        return len(texto)

    def flush(self):
        pass


def avisar_na_tela(texto):
    """Caixa de mensagem do Windows: sem a janela preta, é o único jeito de mostrar um erro."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, "FlightBag", 0x10 | 0x10000)
    except Exception:
        pass


def erro_fatal(tipo, valor, rastro):
    import traceback
    traceback.print_exception(tipo, valor, rastro)
    avisar_na_tela(f"O FlightBag não conseguiu continuar.\n\n{tipo.__name__}: {valor}\n\n"
                   f"Detalhes em:\n{ARQUIVO_REGISTRO}")


if SEM_JANELA and __name__ == "__main__":
    sys.stdout = sys.stderr = RegistroEmArquivo(ARQUIVO_REGISTRO)
    sys.excepthook = erro_fatal

import efb_dados as efbd
import dados_decea as decea
import cartas_mundo
import atc_msfs
import airbus_inibuilds as ini
import altitude_qnh
import subida_descida
import edicao_rota
import pontos_msfs

from SimConnect import SimConnect, AircraftRequests, AircraftEvents

try:
    import msvcrt  # teclas no terminal (Windows)
except ImportError:
    msvcrt = None
if SEM_JANELA:
    msvcrt = None  # não há terminal para ler teclas

try:
    import keyboard  # opcional: atalho global (funciona com o simulador em foco)
except ImportError:
    keyboard = None

# ================= AJUSTES =================
INTERVALO = 0.1                 # segundos entre leituras rápidas
USAR_ROTACAO = True             # usa a velocidade de rotação instantânea do simulador

# --- HDG ---
TOLERANCIA = 0.1                # (mantido por compatibilidade)
TOLERANCIA_JOGADOR = 2.0        # graus: o HDG precisa mudar isso para contar como ajuste seu
CONFIRMACOES_JOGADOR = 2        # leituras seguidas com o HDG mudado para confirmar
RETOMAR_APOS_S = 60             # s sem você mexer no HDG para voltar ao automático (0 = nunca)
PRECISAO = 0.1                  # graus: o HDG tem que ficar no CRS arredondado
ESPERA_APOS_ENVIO = 3.0         # segundos para o knob parar de andar depois de girar
RETOMAR_QUANDO_CRS_MUDAR = True # volta ao automático quando a perna mudar
MUDANCA_DE_PERNA = 5.0          # graus de mudança no CRS que contam como nova perna
# Correção de rota (para voar em modo HDG): HDG = CRS + interceptação - deriva
CORRIGIR_DESVIO = True          # False = HDG igual ao CRS, como antes
GANHO_INTERCEPTO = 3.0          # quanto aumenta o ângulo de interceptação
MAX_INTERCEPTO = 30.0           # graus: ângulo máximo para voltar à rota
ZONA_MORTA_HDG = 2.0            # graus: só gira o knob se o alvo mudar mais que isso
SEM_INTERCEPTO_ULTIMOS_S = 60   # s de voo antes do WP: só mantém o curso (sem interceptar)

# Perto do waypoint: limita a aceleração para a curva acontecer na hora certa
REDUZIR_PERTO_WP = True
TEMPO_ANTES_WP = 90             # segundos de voo antes do INÍCIO da curva do waypoint
REACAO_TAXA_S = 10              # segundos REAIS de antecedência: 90 s de voo passam em 6 s a 16x
TAXA_PERTO_WP = 2               # taxa máxima nesse trecho
BANK_CURVA = 25.0               # graus: inclinação suposta para calcular onde a curva começa
CURVA_SUPOSTA = 90.0            # graus: curva suposta quando a rota não diz (fonte GPS)
CURVA_MAX_CALC = 120.0          # graus: curvas mais fechadas contam como esta
ATRASO_CURVA_S = 10             # s de voo: girar o knob e inclinar (antecipa o HDG na curva)
BANK_EM_CURVA = 15.0            # graus: acima disso há curva em andamento, limita a TAXA_CURVA
CURVA_ALINHADA = 10.0           # graus: trilha a menos disso do curso novo = curva terminada
CURVA_FIRME_S = 10              # s de voo reto e alinhado antes de liberar a taxa
CURVA_ESPERA_MAX_S = 240        # s de voo: não segura a taxa por mais que isso depois do waypoint
SO_EM_MODO_HDG = True           # só mexe no HDG se o piloto automático estiver no modo HDG
CURVA_GRANDE = 3.0              # graus: acima disso, reduz para 2x antes de girar o HDG
# Obs.: o knob anda de 1 em 1 grau, então HDG - CRS pode ficar até 0,5°.

# --- Aceleração ---
# Taxa máxima por avião: se o nome do avião contém o texto, usa aquela taxa.
TAXA_MAXIMA_POR_AVIAO = {
    "172": 16,      # Cessna 172 aguenta 16x
    "SKYHAWK": 16,  # nome do Cessna 172 padrão do MSFS
    "A400M": 8,     # 16x desestabiliza demais o A400M
}
TAXA_MAXIMA_PADRAO = 8          # qualquer outro avião
TAXA_ALTA = TAXA_MAXIMA_PADRAO  # ajustada sozinha ao detectar o avião
TAXA_SEGURA = 1                 # instável em voo: desce direto para esta taxa
TAXA_MANOBRA = 2                # antes de iniciar subida/descida, e taxa máxima instável no chão
TEMPO_ESTAVEL_PARA_SUBIR = 0.5  # segundos estável antes de subir cada degrau
ESPERA_APOS_TAXA = 0.5          # segundos entre um comando de taxa e outro
VERIFICAR_AP = True             # alarme (PC e tablet) se o piloto automático desligar em voo;
                                # na taxa automática também desce para 1x e pausa a aceleração
AP_PAUSAR = True                # se o piloto automático desligar em voo, também PAUSA o simulador
AP_CONFIRMA_S = 0.3             # o AP precisa ficar X segundos desligado (ignora piscadas e troca de modo)
AP_SILENCIO_PERTO_NM = 15       # sem alarme nem pausa a menos de X NM do destino (desligar o AP para pousar)
STD_AUTO = True                 # na subida, passa o altímetro para STD ao passar de STD_ALTITUDE_FT
STD_ALTITUDE_FT = 18000         # pés (altitude indicada)
QNH_AUTO = True                 # na descida, sai do STD para o QNH do destino ao passar de QNH_ALTITUDE_FT
QNH_ALTITUDE_FT = 18000         # pés (altitude indicada)
SUBIR_DESCER_ALTURA_FT = 1000   # não inicia subida nem descida sozinho a menos de X pés do solo
AP_PAUSAR_ALTURA_FT = 1500      # não pausa a menos de X pés do solo (pouso fora do destino, decolagem)
VERIFICAR_ROTA = True           # alarme (PC e tablet) se o avião se afastar muito da rota do GPS
DESVIO_ALARME_NM = 2.0          # distância lateral da rota (NM) que dispara o alarme
DESVIO_ALARME_S = 10            # precisa ficar fora por X segundos seguidos
VERIFICAR_STALL = True          # alarme (PC e tablet) com o aviso de stall; na taxa automática desce já para 1x
REDUZIR_POR_DESVIO = True       # quanto mais longe da rota, menor a taxa máxima (até 1x)
DESVIO_PAUSAR = True            # se continuar fora da rota, desce para 1x e PAUSA o simulador
DESVIO_PAUSA_S = 60             # ... depois de X segundos de alarme sem "ciente"
EXIGIR_AP = False               # True = só acelera com o AP ligado.
                                # O A400M não liga o AUTOPILOT_MASTER padrão, por isso False.
# Ao desestabilizar: desce direto para 1x (TAXA_SEGURA). Na volta, sobe por etapas:
# quanto tempo o avião precisa ficar estável EM CADA TAXA antes de subir.
TEMPO_ESTAVEL_POR_TAXA = {
    1: 0.5,   # 1x -> 2x
    2: 2.0,   # estabiliza em 2x antes de ir a 4x
    4: 3.0,   # segura em 4x antes de ir a 8x
    8: 3.0,   # segura em 8x antes de ir a 16x (aviões que permitem 16x)
}
# --- Chegada ---
DESTINO_MANUAL = ""             # ex.: "SBGR" — nome mostrado no painel
# Coordenadas do destino em graus decimais (ex.: SBGR = -23.4356, -46.4731).
# Com elas preenchidas, a distância é calculada pela posição do avião,
# que é a fonte mais confiável.
DESTINO_LAT = None
DESTINO_LON = None
# De onde vem a distância usada para abrir o menu:
#   "auto"        = plano do SimBrief se carregado, senão coordenadas, senão "ete"
#   "plano"       = pela rota do SimBrief (até o próximo fixo + pernas seguintes)
#   "coordenadas" = linha reta da posição do avião até DESTINO_LAT/LON
#   "ete"         = tempo até o destino (GPS) x velocidade sobre o solo
#   "alvo"        = variável GPS_TARGET_DISTANCE
FONTE_DISTANCIA = "auto"
DISTANCIA_MENU_NM = 30          # milhas náuticas do destino para abrir o menu
CHEGADA_POR_RAMPA = True        # True = para quando o sinal de rampa (vertical path) chegar,
                                # em vez de parar a DISTANCIA_MENU_NM
RAMPA_DIST_MAX_NM = 50          # só aceita o sinal de rampa a menos de X NM do destino
PONTO_PARADA_NM = 1            # com um ponto de parada escolhido: para a X NM dele
DISTANCIA_RESERVA_NM = 10       # com a rampa ligada: se o sinal não vier, para mesmo assim aqui
ACAO_CHEGADA = "menu"           # "menu" = traz o simulador para a frente e aperta ESC
                                # "pausar" = só pausa o simulador (PAUSE_ON)
ATC_AUTO = True                 # responde sozinho ao ATC do simulador (MSFS 2024, janela do ATC aberta)
ATC_ESPERA_S = 3                # segundos entre a mensagem do ATC chegar e a resposta
USAR_TECLADO_GLOBAL = False     # True = escuta o teclado do Windows inteiro (ESC e atalho abaixo).
                                # Desligado por segurança: esse "gancho" de teclado é a única parte
                                # do script que pode travar teclado/mouse do PC se o script engasgar.
ESC_DESCE_PARA_1X = True        # ESC (menu) desce para 1x (precisa: pip install keyboard)
ATALHO_GLOBAL = "ctrl+shift+p"  # funciona com o simulador em foco (precisa: pip install keyboard)

# De onde vem a VS usada na estabilidade:
#   "calculada" = pela variação da altitude (padrão, não oscila em 16x)
#   "fps"       = variável VERTICAL_SPEED tratada como pés/segundo (x60)
#   "fpm"       = variável VERTICAL_SPEED tratada como pés/minuto (sem x60)
FONTE_VS = "fpm"                # a variável do simulador já vem em pés/min
JANELA_VS = 2.0                 # segundos de leitura usados no cálculo da VS

# Estabilidade = o avião NÃO está mudando de atitude rápido.
# Curva firme (bank constante) é estável; bank mudando rápido é instável.
# Velocidades em graus por segundo DE VOO (já descontada a aceleração).
VAR_BANK_OK = 0.8    # °/s MÉDIA na janela: abaixo disso pode subir
VAR_BANK_RUIM = 2.5  # °/s PICO na janela: acima disso desce para 1x
VAR_PITCH_OK = 1.0   # °/s média
VAR_PITCH_RUIM = 3.0 # °/s pico
BANK_LIMITE = 35     # graus: só como segurança (atitude anormal)
JANELA_ESTAB = 1.5   # segundos (reais) observados para medir as variações
MIN_DT_VOO = 0.5     # s de voo: compara leituras com pelo menos esse intervalo
                     # (intervalo minúsculo inflava a variação sem oscilação real)
PICO_CONFIRMADO = True  # pico = 2º maior valor da janela (ignora 1 leitura isolada)

# Vertical: subir ou descer com VS constante é estável; VS MUDANDO rápido é instável.
VAR_VS_OK = 100      # fpm/s MÉDIA: VS mudando mais devagar -> pode subir a taxa
VAR_VS_RUIM = 600    # fpm/s PICO: VS mudando mais rápido -> desce para 1x (≈ 0,3 g)
PITCH_LIMITE = 25    # graus: só como segurança (atitude anormal)
VS_LIMITE = 3000     # pés/min: só como segurança

# Balanço: vai e volta amplo, mesmo devagar (a velocidade de mudança sozinha não vê:
# bank de -20° a +20° a cada 60 s muda só 2°/s). Valores de um extremo ao outro.
BALANCO_BANK = 10    # graus
BALANCO_PITCH = 5    # graus
BALANCO_VS = 2000    # pés/min
BALANCO_INTERVALO_S = 60    # s de voo: tempo máximo entre uma virada e a outra; também é
                            # o tempo calmo exigido depois da última para voltar a acelerar

LEITURA_TOLERANCIA_S = 2.0  # s: leitura vazia por menos que isso mantém a taxa, se o avião estava estável

# Curva: valores do painel
RUMO_OK = 3.0        # graus: proa x HDG, ou trilha x CRS
GIRO_OK = 0.5        # graus por segundo de voo
REDUZIR_ANTES_DA_CURVA = True   # desce direto para TAXA_CURVA ANTES de girar o HDG numa curva
CURVA_REDUZIR = 10.0            # graus: curva a partir da qual reduz antes de girar
TAXA_CURVA = 2                  # taxa máxima durante a curva
CURVA_TERMINOU = 5.0            # graus: proa a menos disso do HDG = curva terminada (libera subir)

# Subida/descida: altitude atual x altitude selecionada no piloto automático
USAR_ALT_ALVO = True # False se o A400M não usar a altitude padrão do AP
ALT_ALVO_OK = 150    # pés: diferença aceita para considerar "nivelado no alvo"
VS_NIVELADO = 100    # pés/min: abaixo disso o painel mostra "nivelado"
# ===========================================


# ---------------- Leitura ----------------
def ler(aq, nome):
    try:
        return aq.get(nome)
    except Exception:
        return None


def adiantar(pedidos, essenciais=0):
    """Pede várias variáveis de uma vez e espera todas juntas. Uma a uma, cada leitura espera
    um quadro do simulador: com umas 25 por ciclo o avião só era visto a cada 1,5 s (12 s de
    voo em 8x). O valor fica guardado no próprio pedido por 50 ms, então `ler` não espera de
    novo. Os primeiros `essenciais` da lista merecem uma espera maior."""
    espera = []
    for n, pedido in enumerate(pedidos):
        try:
            if pedido is not None and pedido._deff_test():
                pedido.sm.request_data(pedido)
                espera.append((n < essenciais, pedido))
        except Exception:
            pass                                    # essa fica para a leitura normal
    faltam, inicio = espera, time.time()
    novidade = inicio
    while faltam:
        time.sleep(0.005)
        agora = time.time()
        restam = [x for x in faltam if x[1].outData is None]
        if len(restam) < len(faltam):
            novidade = agora
        faltam = restam
        paciencia = 0.15 if any(essencial for essencial, _ in faltam) else 0.05
        if agora - novidade > paciencia or agora - inicio > 0.6:
            break
    for _, pedido in espera:                        # quem não respondeu fica None, sem nova espera
        pedido.LastData = int(time.time() * 1000)


def pedido_de(aq, nome):
    try:
        return aq.find(nome)
    except Exception:
        return None


def pedido_indexado(aq, nome, indice):
    """Um pedido para cada índice. Trocar o índice do mesmo pedido (motor 1, motor 2...)
    redefinia a variável no simulador a cada leitura. None se a biblioteca não a conhece."""
    guardados = aq.__dict__.setdefault("_por_indice", {})
    if (nome, indice) not in guardados:
        try:
            modelo = aq.find(f"{nome}:index")
            variavel, unidade = modelo.definitions[0]
            guardados[nome, indice] = type(modelo)(
                (variavel.replace(b":index", b":%d" % indice), unidade), modelo.sm, _time=50)
        except Exception:
            return None
    return guardados[nome, indice]


SEM_RESPOSTA = {}               # (nome, índice) -> [falhas seguidas, quando tentar de novo]


def desistiu_de(nome, indice):
    """Variável que este avião não tem (ex.: torque no A321) não atrasa todos os ciclos."""
    falhas, volta = SEM_RESPOSTA.get((nome, indice), (0, 0))
    return falhas >= 3 and time.time() < volta


def ler_indexada(aq, nome, indice):
    if desistiu_de(nome, indice):
        return None
    try:
        valor = pedido_indexado(aq, nome, indice).value
    except Exception:
        valor = None
    if valor is None:
        falhas = SEM_RESPOSTA.get((nome, indice), (0, 0))[0] + 1
        SEM_RESPOSTA[nome, indice] = (falhas, time.time() + 60)
    else:
        SEM_RESPOSTA.pop((nome, indice), None)
    return valor


def em_graus(v):
    """Valor que já vem em graus (ex.: HDG bug = 260.0)."""
    return None if v is None else v % 360


# Unidade dos ângulos que a biblioteca SimConnect entrega (proa, trilha, CRS
# do GPS, bank, pitch, rotação). Uma atualização pode mudar de radianos para graus.
#   "auto"     = detecta sozinho (valor acima de 6,28 só existe em graus)
#   "radianos" ou "graus" = força
UNIDADE_ANGULOS = "auto"
_unidade = {"graus": False, "detectado_em": None}


def angulos_em_graus():
    if UNIDADE_ANGULOS == "graus":
        return True
    if UNIDADE_ANGULOS == "radianos":
        return False
    return _unidade["graus"]


def observar_unidade(*brutos):
    """Proa/trilha/CRS acima de 2π só podem estar em graus."""
    if UNIDADE_ANGULOS != "auto" or _unidade["graus"]:
        return
    for v in brutos:
        if isinstance(v, (int, float)) and abs(v) > 2 * math.pi + 0.1:
            _unidade["graus"] = True
            _unidade["detectado_em"] = v
            # leituras antigas estavam na unidade errada: descarta
            historico_estab.clear()
            historico_proa.clear()
            return


def de_radianos(v):
    """Direção (proa, trilha, CRS do GPS) -> graus 0-360, na unidade detectada."""
    if v is None:
        return None
    return (v if angulos_em_graus() else math.degrees(v)) % 360


def angulo_de_radianos(v):
    """Ângulo com sinal (bank, pitch) -> graus, na unidade detectada."""
    if v is None:
        return None
    return v if angulos_em_graus() else math.degrees(v)


def rotacao_graus_s(v):
    """Velocidade de rotação -> °/s. Valores absurdos (> 90°/s) são ignorados."""
    if not isinstance(v, (int, float)):
        return None
    r = abs(v if angulos_em_graus() else math.degrees(v))
    return r if r <= 90 else None


def diferenca(a, b):
    """Menor diferença entre dois ângulos (ex.: 359° e 1° -> 2°)."""
    return abs((a - b + 180) % 360 - 180)


def erro_com_sinal(alvo, atual):
    """Quanto falta girar: positivo = direita (INC), negativo = esquerda (DEC)."""
    return (alvo - atual + 180) % 360 - 180


def ler_crs(aq):
    if ler(aq, "GPS_DRIVES_NAV1"):
        return de_radianos(ler(aq, "GPS_WP_DESIRED_TRACK")), "GPS"
    return em_graus(ler_indexada(aq, "NAV_OBS", 1)), "NAV1"


def distancia_nm(lat1, lon1, lat2, lon2):
    """Distância em linha reta (círculo máximo) em milhas náuticas."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(a))


def rumo_verdadeiro(lat1, lon1, lat2, lon2):
    """Rumo inicial (graus verdadeiros) do ponto 1 para o 2, em círculo máximo."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2),
                                   math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)))


def perna_mais_proxima(fixos, lat, lon):
    """Perna da rota mais perto do avião. Devolve (índice do fixo no fim da perna,
    distância do avião até a perna em NM, fração percorrida da perna) ou None."""
    if not fixos or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    pts = [(i, f) for i, f in enumerate(fixos) if f.get("lat") is not None and f.get("lon") is not None]
    melhor = None
    for (_, a), (j, b) in zip(pts, pts[1:]):
        cl = math.cos(math.radians((a["lat"] + b["lat"] + 2 * lat) / 4))
        bx, by = (b["lon"] - a["lon"]) * 60 * cl, (b["lat"] - a["lat"]) * 60
        px, py = (lon - a["lon"]) * 60 * cl, (lat - a["lat"]) * 60
        comp2 = bx * bx + by * by
        t = 0.0 if comp2 == 0 else (px * bx + py * by) / comp2
        tc = min(1.0, max(0.0, t))
        afast = math.hypot(px - tc * bx, py - tc * by)
        lado = 1 if (bx * py - by * px) < 0 else -1          # + = avião à direita da perna
        if melhor is None or afast <= melhor[1] + 0.05:     # empate no fixo: fica a perna seguinte
            melhor = (j, afast, t, lado * afast)
    return melhor


def plano_ativo():
    """Fixos do plano escolhido como fonte do voo (SimBrief ou arquivo .PLN).
    [] quando a fonte ativa é o GPS do avião, ou se o plano ainda não foi carregado."""
    dados = {"simbrief": plano["dados"], "pln": PLANO_PLN.get("dados")}.get(PLANO_ESCOLHA["tipo"]) or {}
    # TOC e TOD não são pontos de curva: ficam fora do cálculo
    return [f for f in dados.get("fixos") or [] if f.get("lat") is not None and f.get("lon") is not None
            and (f.get("ident") or "").upper() not in ("TOC", "TOD")]


_seguindo = {"rota": None, "perna": None}      # perna atual do plano (evita pular para outra parte da rota)


def perna_atual(rota, lat, lon, no_chao):
    """Como perna_mais_proxima, mas continua da perna em que o avião estava: numa rota que
    se cruza ou passa duas vezes no mesmo lugar, não pula para a outra parte."""
    chave = [(f["lat"], f["lon"]) for f in rota]
    if _seguindo["rota"] != chave:
        _seguindo.update(rota=chave, perna=1 if no_chao else None, virando=None)
    k = _seguindo["perna"]
    achada = perna_mais_proxima(rota, lat, lon)
    if k is not None and achada is not None:
        perto = perna_mais_proxima(rota[k - 1:k + 3], lat, lon)
        if perto is not None and perto[1] <= achada[1] + 5:
            achada = (perto[0] + k - 1,) + perto[1:]
    if achada is None:
        return None
    j, afast, t, xtk = achada
    a, b = rota[j - 1], rota[j]
    if 0 <= t <= 1 and (a["lat"], a["lon"]) != (b["lat"], b["lon"]):
        xtk = desvio_do_circulo_maximo(a, b, lat, lon)      # a reta do mapa erra em pernas longas
        afast = abs(xtk)
    if afast <= PONTOS_ROTA_LONGE_NM:
        _seguindo["perna"] = j
    return j, afast, t, xtk


def seguir_plano(d):
    """Com o SimBrief ou um .PLN como fonte ativa, o próximo ponto, a distância, o curso e o
    desvio vêm TODOS do plano, pela posição do avião. Nunca mistura plano com GPS: ou o
    conjunto inteiro vem do plano, ou (GPS ativo, plano longe do voo) inteiro do GPS."""
    fixos = plano_ativo()
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    if not fixos or lat is None:
        return
    rota, origem = fixos, plano["dados"] if PLANO_ESCOLHA["tipo"] == "simbrief" else None
    if origem and origem.get("origem_lat") is not None and origem.get("origem_lon") is not None:
        # a lista do SimBrief começa depois da decolagem: inclui a perna da origem
        rota = [{"lat": origem["origem_lat"], "lon": origem["origem_lon"]}] + fixos
    perna = perna_atual(rota, lat, lon, d.get("chao"))
    if perna is None:
        return
    j, afast, t = perna[0], perna[1], perna[2]
    if afast > PONTOS_ROTA_LONGE_NM:
        d["plano_longe"] = afast                # plano de outro voo: vale o GPS
        if INI["leitor"] is not None:
            d["crs"] = None                     # A321LR: o GPS dele não serve para girar o HDG
        return
    a, b = rota[j - 1], rota[j]
    dist = distancia_nm(lat, lon, b["lat"], b["lon"])
    brg = rumo_verdadeiro(lat, lon, b["lat"], b["lon"])
    crs, xtk = brg, None                        # até o primeiro ponto: direto para ele
    if j >= 2 and t <= 1:                       # j = 1 é a saída (vetores, SID): não mede desvio
        xtk = perna[3]
        # curso da perna aqui onde o avião está: brg - crs = -asen(xtk / dist)
        if dist > abs(xtk):
            crs = brg + math.degrees(math.asin(xtk / dist))
        else:
            crs = rumo_verdadeiro(a["lat"], a["lon"], b["lat"], b["lon"])
    elif t > 1 and j == len(rota) - 1:
        crs = None                              # passou do último ponto
    decl = declinacao()
    d["prox_id"], d["prox_dist"] = b.get("ident"), dist
    d["prox_lat"], d["prox_lon"] = b["lat"], b["lon"]
    d["restante_plano"] = dist + (b.get("restante_nm") or 0.0)
    d["xtk_plano"] = xtk
    d["brg"] = None if decl is None else (brg - decl) % 360
    d["crs"] = None if decl is None or crs is None else (crs - decl) % 360
    # posição na rota: índice, em plano_ativo(), do próximo ponto (len = passou do último)
    preparar_curva(d, rota, j, dist, xtk, decl)
    k = j - (len(rota) - len(fixos))
    passou_do_fim = t > 1 and j == len(rota) - 1
    d["plano_prox_k"] = k + 1 if passou_do_fim else k
    d["plano_prox_uid"] = "fim" if passou_do_fim else b.get("uid")
    d["fonte"] = "SimBrief" if PLANO_ESCOLHA["tipo"] == "simbrief" else ".PLN"
    d["prox_pelo_plano"] = True


def curva_no_fixo(rota, i):
    """Graus que a rota vira no fixo i (+ = direita). None se não há perna antes ou depois dele."""
    if not 0 < i < len(rota) - 1:
        return None
    a, b, c = rota[i - 1], rota[i], rota[i + 1]
    if (a["lat"], a["lon"]) == (b["lat"], b["lon"]) or (b["lat"], b["lon"]) == (c["lat"], c["lon"]):
        return None
    chegada = rumo_verdadeiro(b["lat"], b["lon"], a["lat"], a["lon"]) + 180     # curso ao chegar em b
    return erro_com_sinal(rumo_verdadeiro(b["lat"], b["lon"], c["lat"], c["lon"]), chegada)


def preparar_curva(d, rota, j, dist, xtk, decl):
    """Curva do próximo fixo do plano. Preenche:
    - curva_graus: quanto a rota vira nele (0 no último);
    - crs_curva: curso da perna seguinte, quando já é hora de começar a virar (modo HDG);
    - folga_curva: NM que o avião corta por dentro da curva, que não é desvio da rota."""
    gs = d.get("gs")
    graus = curva_no_fixo(rota, j)
    d["curva_graus"] = 0.0 if graus is None else graus
    if graus is not None and abs(graus) >= CURVA_REDUZIR and isinstance(gs, (int, float)) and gs >= 30:
        b, c = rota[j], rota[j + 1]
        antes = antecipacao_da_curva(gs, graus) + gs * ATRASO_CURVA_S / 3600
        antes = min(antes, distancia_nm(b["lat"], b["lon"], c["lat"], c["lon"]) / 2)
        if dist <= antes:
            _seguindo["virando"] = j
        elif _seguindo.get("virando") == j and dist > antes * 1.5:
            _seguindo["virando"] = None
        if _seguindo.get("virando") == j and decl is not None:
            d["crs_curva"] = (rumo_verdadeiro(b["lat"], b["lon"], c["lat"], c["lon"]) - decl) % 360
    # a curva do fixo que vem e a do que acabou de passar
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    for i in (j - 1, j):
        g = curva_no_fixo(rota, i)
        if g is None or xtk is None or xtk * g <= 0:        # só vale por dentro da curva
            continue
        if distancia_nm(lat, lon, rota[i]["lat"], rota[i]["lon"]) <= antecipacao_da_curva(gs, g) * 1.3:
            corte = raio_da_curva(gs) * (1 - math.cos(math.radians(min(abs(g), CURVA_MAX_CALC) / 2)))
            d["folga_curva"] = max(d.get("folga_curva") or 0.0, corte)


def desvio_do_circulo_maximo(a, b, lat, lon):
    """Desvio (NM, + = à direita) da linha a -> b. Em pernas longas a linha reta do mapa erra
    vários NM."""
    ate = distancia_nm(a["lat"], a["lon"], lat, lon) / 3440.065
    ang = (rumo_verdadeiro(a["lat"], a["lon"], lat, lon)
           - rumo_verdadeiro(a["lat"], a["lon"], b["lat"], b["lon"]))
    return math.asin(math.sin(ate) * math.sin(math.radians(ang))) * 3440.065


_declinacao = {"graus": None, "ciclo": 0}


def ler_declinacao(aq):
    """Declinação magnética (graus, leste +) = proa verdadeira - proa magnética, lidas juntas.
    Muda devagar: basta de vez em quando."""
    _declinacao["ciclo"] += 1
    if _declinacao["graus"] is not None and _declinacao["ciclo"] % 50:
        return
    verd = de_radianos(ler(aq, "PLANE_HEADING_DEGREES_TRUE"))
    mag = de_radianos(ler(aq, "PLANE_HEADING_DEGREES_MAGNETIC"))
    if verd is not None and mag is not None:
        _declinacao["graus"] = erro_com_sinal(verd, mag)


def declinacao():
    return _declinacao["graus"]


def escolher_distancia(d):
    """Calcula a distância por coordenadas e escolhe a fonte usada."""
    if d.get("gps_vazio"):
        d["prox_dist"] = d["brg"] = None        # sem rota no GPS, zero não é distância
    antes = dict(d)
    try:
        seguir_plano(d)
    except Exception:                           # nunca derruba a leitura: volta tudo ao GPS
        d.clear()
        d.update(antes)
    d["dist_coord"] = None
    if (DESTINO_LAT is not None and DESTINO_LON is not None
            and isinstance(d["lat"], (int, float)) and isinstance(d["lon"], (int, float))):
        d["dist_coord"] = distancia_nm(d["lat"], d["lon"], DESTINO_LAT, DESTINO_LON)
    d["dist_plano"] = distancia_pelo_plano(d) if plano["dados"] else None
    pln = PLANO_PLN.get("dados") if PLANO_ESCOLHA["tipo"] in ("pln", "gps") else None
    d["dist_pln"] = distancia_pelo_pln(d, pln) if pln else None
    if d.get("prox_pelo_plano"):
        d["dist_plano" if PLANO_ESCOLHA["tipo"] == "simbrief" else "dist_pln"] = d["restante_plano"]
    if not d.get("destino_id") and pln and pln.get("destino"):
        d["destino_id"] = pln["destino"]                 # o A400M não informa o destino ao GPS
    # SimBrief de outro voo não vale: com .PLN de destino diferente, fica o .PLN
    simbrief_ok = d["dist_plano"] is not None and not (
        pln and d["dist_pln"] is not None
        and (plano["dados"] or {}).get("destino") not in (None, pln.get("destino")))
    fonte = FONTE_DISTANCIA
    escolha = PLANO_ESCOLHA["tipo"]
    if fonte == "auto" and escolha == "simbrief" and d["dist_plano"] is not None:
        fonte = "plano"
    elif fonte == "auto" and escolha == "pln" and d["dist_pln"] is not None:
        fonte = "pln"
    elif fonte == "auto" and escolha == "destino" and d["dist_coord"] is not None:
        fonte = "coordenadas"
    elif fonte == "auto":
        fonte = ("plano" if simbrief_ok else
                 "pln" if d["dist_pln"] is not None else
                 "coordenadas" if d["dist_coord"] is not None else "ete")
    d["fonte_dist"] = fonte
    d["dist_destino"] = {"plano": d["dist_plano"], "pln": d["dist_pln"], "coordenadas": d["dist_coord"],
                         "ete": d["dist_ete"], "alvo": d["dist_alvo"]}.get(fonte)
    d["dist_parada"] = distancia_ponto_parada(d)
    return d


# Ponto de parada escolhido pelo jogador (fixo da rota ou aeroporto). Vale só nesta execução.
# modo: "auto" = sinal de rampa / distância ao destino; "ponto" = perto do ponto "nome";
#       "pontos" = depois de o avião atingir "qtd" pontos da rota
PONTO_PARADA = {"modo": "auto", "nome": "", "lat": None, "lon": None, "fonte": "", "qtd": 0, "versao": 0}
MODOS_PARADA = {"auto": "sinal de rampa ou distância ao destino", "ponto": "perto de um ponto",
                "pontos": "depois de N pontos da rota"}


def fixos_da_rota():
    """Fixos do plano em uso (SimBrief, ou o .PLN se foi o escolhido)."""
    if PLANO_ESCOLHA["tipo"] == "pln" and PLANO_PLN.get("dados"):
        return PLANO_PLN["dados"].get("fixos") or []
    if plano["dados"]:
        return plano["dados"].get("fixos") or []
    return []


PONTOS_ROTA_LONGE_NM = 30   # mais longe que isso da rota: não conta pontos (plano não bate com o voo)


def pontos_atingidos(d):
    """Versão protegida: um erro aqui nunca pode derrubar a leitura nem a tela."""
    try:
        return _pontos_atingidos(d)
    except Exception:
        return None


def _pontos_atingidos(d):
    """Quantos pontos da rota o avião já atingiu, pela POSIÇÃO do avião sobre a rota
    (o GPS pode apontar direto para um ponto lá na frente, ex.: o destino).
    None se não há plano, posição, ou se o avião está longe da rota."""
    fixos = fixos_da_rota()
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    perna = perna_mais_proxima(fixos, lat, lon)
    if perna is None:
        return None
    j, afast, t = perna[:3]
    d["afastamento_rota"] = afast
    primeiro = next((i for i, f in enumerate(fixos) if f.get("lat") is not None), 0)
    segundo = next((i for i, f in enumerate(fixos) if f.get("lat") is not None and i > primeiro), j)
    if t < 0 and j == segundo:
        # antes do primeiro ponto (decolando, subindo para o TOC): 0 atingidos, se estiver
        # razoavelmente perto dele (a perna origem -> primeiro ponto não está na lista)
        f0 = fixos[primeiro]
        if distancia_nm(lat, lon, f0["lat"], f0["lon"]) <= 300:
            d["afastamento_rota"] = 0.0
            return primeiro
    if afast > PONTOS_ROTA_LONGE_NM:
        return None
    return j


def definir_parada(modo, nome=None, qtd=None):
    """Troca o modo de parada. Devolve (ok, mensagem)."""
    if modo not in MODOS_PARADA:
        return False, "Modo de parada desconhecido."
    if modo == "ponto":
        return definir_ponto_parada(nome)
    if modo == "pontos":
        try:
            qtd = int(qtd)
        except (TypeError, ValueError):
            return False, "Informe quantos pontos da rota."
        fixos = fixos_da_rota()
        if not fixos:
            return False, "Carregue o plano (SimBrief ou .PLN) para parar por quantidade de pontos."
        if not 1 <= qtd <= len(fixos):
            return False, f"A rota tem {len(fixos)} pontos: escolha de 1 a {len(fixos)}."
        alvo = fixos[qtd - 1]
        ja = pontos_atingidos(dict(ULTIMO.get("d") or {}))
        aviso = (f" Atenção: o avião já atingiu {ja} pontos, então vai parar assim que estiver no ar."
                 if ja is not None and ja >= qtd else "")
        PONTO_PARADA.update(modo="pontos", qtd=qtd, nome="", lat=alvo.get("lat"), lon=alvo.get("lon"),
                            fonte=alvo.get("ident") or "", versao=PONTO_PARADA["versao"] + 1)
        return True, f"Vai parar ao atingir {qtd} pontos da rota (o último é {alvo.get('ident') or '?'}).{aviso}"
    PONTO_PARADA.update(modo="auto", nome="", lat=None, lon=None, fonte="", qtd=0,
                        versao=PONTO_PARADA["versao"] + 1)
    return True, ("Parada pelo sinal de rampa ou pela distância ao destino." if CHEGADA_POR_RAMPA
                  else f"Parada a {DISTANCIA_MENU_NM:g} NM do destino.")


def achar_ponto(nome):
    """Procura o ponto pelo nome: fixos do SimBrief, do .PLN e aeroportos. Devolve dict ou None."""
    nome = re.sub(r"[^A-Z0-9]", "", (nome or "").upper())
    if not nome:
        return None
    listas = [("plano do SimBrief", (plano["dados"] or {}).get("fixos") or []),
              ("arquivo .PLN", (PLANO_PLN.get("dados") or {}).get("fixos") or [])]
    for fonte, fixos in listas:
        for f in reversed(fixos):           # o último com esse nome (o mais perto do destino)
            if (f.get("ident") or "").upper() == nome and f.get("lat") is not None:
                return {"nome": nome, "lat": f["lat"], "lon": f["lon"], "fonte": fonte}
    if BASE.pronta:
        ap = BASE.aeroportos.get(nome)
        if ap:
            return {"nome": nome, "lat": ap["lat"], "lon": ap["lon"], "fonte": "aeroporto"}
    return None


def definir_ponto_parada(nome):
    """Escolhe (ou limpa, com nome vazio) o ponto de parada. Devolve (ok, mensagem)."""
    nome = re.sub(r"[^A-Z0-9]", "", (nome or "").upper())
    if not nome:
        return definir_parada("auto")
    p = achar_ponto(nome)
    if p is None and not BASE.pronta:
        garantir_bases()
        for _ in range(150):
            if BASE.pronta or BASE.estado == "erro":
                break
            time.sleep(0.1)
        p = achar_ponto(nome)
    if p is None:
        return False, (f"Não achei o ponto {nome} no plano do SimBrief, no .PLN nem nos aeroportos. "
                       "Confira o nome como aparece na rota.")
    PONTO_PARADA.update(p, modo="ponto", qtd=0, versao=PONTO_PARADA["versao"] + 1)
    return True, f"Vai parar a {PONTO_PARADA_NM:g} NM de {nome} ({p['fonte']})."


# ---- Altitude e QNH: na hora ou depois de um ponto ----
GATILHOS = altitude_qnh.Gatilhos()


def passou_pela_rota(d, g):
    """O ponto do gatilho já ficou para trás na rota ativa? None se ele não está nela (ou se a
    rota não está sendo seguida): aí vale só a distância até o ponto."""
    k = d.get("plano_prox_k")
    if k is None:
        return None
    indices = [i for i, f in enumerate(plano_ativo())
               if (f.get("ident") or "").upper() == g["nome"]
               and abs(f["lat"] - g["lat"]) < 0.001 and abs(f["lon"] - g["lon"]) < 0.001]
    return indices[-1] < k if indices else None


def ponto_do_gatilho(nome):
    """Ponto pelo nome: primeiro a rota ativa, depois o próximo ponto do GPS, o resto em achar_ponto."""
    nome = re.sub(r"[^A-Z0-9]", "", (nome or "").upper())
    for f in reversed(plano_ativo()):
        if nome and (f.get("ident") or "").upper() == nome:
            return {"nome": nome, "lat": f["lat"], "lon": f["lon"]}
    b = efb["brutos"]
    if nome and PLANO_ESCOLHA["tipo"] in ("gps", "destino"):
        lat, lon = posicao_graus(b.get("gps_prox_lat"), b.get("gps_prox_lon"))
        if nome == (texto(lento["brutos"].get("prox_bruto")) or "").upper() and lat and lon:
            return {"nome": nome, "lat": lat, "lon": lon}
    return achar_ponto(nome)


def mudar_std(corpo):
    """Chaves e altitudes do STD na subida e do QNH do destino na descida. Ficam salvas."""
    mudou = []
    for prefixo, nome in (("std", "STD"), ("qnh", "QNH")):
        if prefixo + "_altitude" in corpo:
            try:
                pes = altitude_qnh.numero(corpo[prefixo + "_altitude"])
            except (TypeError, ValueError):
                pes = None
            if pes is None or not altitude_qnh.STD_MIN <= pes <= altitude_qnh.STD_MAX:
                return False, (f"Digite a altitude do {nome} em pés, "
                               f"de {altitude_qnh.STD_MIN} a {altitude_qnh.STD_MAX}.")
            definir(nome + "_ALTITUDE_FT", int(round(pes)))
            mudou.append(nome)
        if prefixo + "_auto" in corpo:
            definir(nome + "_AUTO", bool(corpo[prefixo + "_auto"]))
            mudou.append(nome)
    try:
        salvar_ajustes()
    except Exception:
        pass
    textos = {"STD": (f"Na subida, altímetro em STD a {STD_ALTITUDE_FT:g} pés." if STD_AUTO
                      else "STD automático na subida desligado."),
              "QNH": (f"Na descida, QNH do destino a {QNH_ALTITUDE_FT:g} pés." if QNH_AUTO
                      else "QNH do destino na descida desligado.")}
    msg = " ".join(textos[n] for n in dict.fromkeys(mudou))
    registrar(msg, VERDE)
    return True, msg


QNH_DESTINO = {"icao": None, "qnh": None, "momento": 0.0, "buscando": False}   # QNH do METAR, hPa


def destino_do_voo(d):
    do_plano = (plano["dados"] or {}).get("destino")
    if PLANO_ESCOLHA["tipo"] == "simbrief" and do_plano:
        return do_plano.upper()
    return (d.get("destino_id") or do_plano or "").upper() or None


def preparar_qnh_destino(icao):
    """Busca o METAR do destino em segundo plano, antes de precisar dele: o laço nunca espera a
    internet. Renova a cada 10 min; se falhar, tenta de novo em 1 min."""
    q = QNH_DESTINO
    vale = 600 if q["qnh"] is not None else 60
    if not icao or q["buscando"] or (q["icao"] == icao and time.time() - q["momento"] < vale):
        return
    q["buscando"] = True

    def buscar():
        qnh = None
        try:
            qnh = (clima_de(icao) or {}).get("qnh")
            if qnh is None:
                clima_unico.pop(icao, None)         # não guarda a falha por 10 min
        except Exception:
            pass
        q.update(icao=icao, qnh=qnh, momento=time.time(), buscando=False)
    threading.Thread(target=buscar, daemon=True).start()


def pedir_altitude(corpo):
    """Pedido da tela: {altitude?, qnh?, ponto?}, {apagar: id} ou
    {std_auto?, std_altitude?, qnh_auto?, qnh_altitude?}.
    Devolve (ok, mensagem)."""
    if any(k in corpo for k in ("std_auto", "std_altitude", "qnh_auto", "qnh_altitude")):
        return mudar_std(corpo)
    if corpo.get("apagar") is not None:
        ok = GATILHOS.apagar(corpo["apagar"])
        return ok, "Gatilho apagado." if ok else "Esse gatilho já não existe."
    alt, qnh, erro = altitude_qnh.validar(corpo.get("altitude"), corpo.get("qnh"))
    if erro:
        return False, erro
    if "ponto" not in corpo:                            # na hora
        if SESSAO["estado"] != "conectado":
            return False, "Conecte ao simulador primeiro."
        PEDIDOS["altitude"].append((alt, qnh))
        return True, "Enviado: " + altitude_qnh.descrever(alt, qnh)
    if not str(corpo["ponto"] or "").strip():
        return False, "Digite o nome do ponto."
    p = ponto_do_gatilho(str(corpo["ponto"]))
    if p is None:
        if not BASE.pronta:
            garantir_bases()
        return False, ("Não achei esse ponto na rota nem nos aeroportos. "
                       "Confira o nome como aparece na tela Rota.")
    if passou_pela_rota(ULTIMO.get("d") or {}, p):
        return False, f"O avião já passou por {p['nome']}."
    return GATILHOS.acrescentar(p, alt, qnh)


# ---- Mudanças na rota do SimBrief: altitude dos pontos, pontos a mais, ajuste ponto a ponto ----
EDICAO = edicao_rota.Edicao(os.path.join(os.path.dirname(os.path.abspath(__file__)), "edicoes_rota.json"))
ALT_AUTO = {"ligado": False, "alt": None, "ponto": None, "situacao": ""}   # ajuste em cada ponto
VERTICAL = {"ligado": False, "comando": None, "airbus": False, "andamento": False,
            "testando": False, "resultado": ""}   # iniciar a subida/descida em cada ponto
COMANDOS_VERTICAIS = {}         # avião -> comando de subida/descida que funcionou nele (salvo)
ALT_AUTO_FIRME_S = 1.5          # s reais com o mesmo próximo ponto antes de trocar a altitude
OUTRO_LUGAR_NM = 100            # dois pontos com o mesmo nome: escolhe sozinho se o outro fica isto mais longe


def proximo_da_rota():
    """Índice, no plano do SimBrief, do próximo ponto do avião. 0 no chão, desconectado ou fora da rota."""
    d = ULTIMO.get("d") or {}
    if SESSAO["estado"] != "conectado" or d.get("chao") is not False or PLANO_ESCOLHA["tipo"] != "simbrief":
        return 0
    if d.get("plano_prox_uid") == "fim":
        return len(EDICAO.itens)
    return EDICAO.indice(d.get("plano_prox_uid")) or 0


def adotar_plano(novo):
    """O plano com as mudanças passa a valer no programa inteiro."""
    antes = (plano["dados"] or {}).get("fixos") or []
    plano["dados"], plano["indice"] = novo, 0
    if PONTO_PARADA["modo"] == "pontos" and PLANO_ESCOLHA["tipo"] != "pln" and antes:
        # parada no N-ésimo ponto: continua no mesmo ponto, que pode ter mudado de número
        uid = antes[min(PONTO_PARADA["qtd"], len(antes)) - 1].get("uid")
        k = next((i for i, f in enumerate(novo["fixos"]) if f["uid"] == uid), None)
        if k is None:
            k = min(PONTO_PARADA["qtd"], len(novo["fixos"])) - 1
        f = novo["fixos"][k]
        PONTO_PARADA.update(qtd=k + 1, lat=f.get("lat"), lon=f.get("lon"), fonte=f.get("ident") or "")


def candidatos_a_ponto(nome):
    """Pontos com esse nome: cartas já lidas, base do simulador, VOR/NDB e aeroportos.
    Devolve (lista com "dist" = NM até a rota, do mais perto ao mais longe; aviso ou None)."""
    dados, achados, aviso = plano["dados"], [], None
    for icao in (dados.get("destino"), dados.get("alternado"), dados.get("origem")):
        for a in pontos_msfs.guardadas(icao):
            for p in a["pontos"] + [x for t in a["transicoes"] for x in t["pontos"]]:
                if p["nome"] == nome:
                    achados.append({"nome": nome, "lat": p["lat"], "lon": p["lon"], "fonte": f"carta de {icao}"})
    if SESSAO["estado"] == "conectado":
        try:
            achados += [{"nome": nome, "lat": p["lat"], "lon": p["lon"], "fonte": "simulador"}
                        for p in pontos_msfs.procurar(nome)]
        except (pontos_msfs.ErroPontos, OSError) as ex:
            aviso = str(ex)
    else:
        aviso = "Sem o simulador conectado, só procuro VOR, NDB e aeroportos."
    if BASE.pronta:
        achados += [{"nome": nome, "lat": n[3], "lon": n[4], "fonte": n[2]} for n in BASE.navaids if n[0] == nome]
        ap = BASE.aeroportos.get(nome)
        if ap:
            achados.append({"nome": nome, "lat": ap["lat"], "lon": ap["lon"], "fonte": "aeroporto"})
    else:
        garantir_bases()
    unicos = []
    for p in achados:
        if all(distancia_nm(p["lat"], p["lon"], u["lat"], u["lon"]) > edicao_rota.MESMO_PONTO_NM for u in unicos):
            unicos.append(dict(p, dist=edicao_rota.afastamento(p, dados["fixos"])))
    return sorted(unicos, key=lambda p: p["dist"]), aviso


def _acrescentar_ponto(corpo, resposta):
    nome = re.sub(r"[^A-Z0-9]", "", str(corpo.get("nome") or "").upper())[:8]
    if not nome:
        raise ValueError("Digite o nome do ponto.")
    alt = edicao_rota.ler_altitude(corpo.get("altitude"))
    if str(corpo.get("coordenadas") or "").strip():
        lat, lon = edicao_rota.ler_coordenadas(str(corpo["coordenadas"]))
        p = {"nome": nome, "lat": lat, "lon": lon}
    else:
        achados, aviso = candidatos_a_ponto(nome)
        if not achados:
            raise ValueError(f"Não achei {nome}. {aviso or ''} Confira o nome ou digite as coordenadas da carta.")
        if len(achados) > 1 and achados[1]["dist"] - achados[0]["dist"] < OUTRO_LUGAR_NM:
            resposta["candidatos"] = achados[:6]
            raise ValueError(f"Há mais de um {nome}. Escolha qual.")
        p = achados[0]
    with EDICAO.trava:
        primeiro, fixos = proximo_da_rota(), plano["dados"]["fixos"]
        if any(edicao_rota.ident(f) == nome and edicao_rota.tem_posicao(f)
               and distancia_nm(f["lat"], f["lon"], p["lat"], p["lon"]) < edicao_rota.MESMO_PONTO_NM
               for f in fixos[primeiro:]):
            raise ValueError(f"{nome} já está na rota. Toque nele para mudar a altitude.")
        if corpo.get("depois"):
            k = EDICAO.indice(corpo["depois"])
            if k is None:
                raise ValueError("A rota mudou. Tente de novo.")
            k += 1
            if k < primeiro:
                raise ValueError("O avião já passou dessa parte da rota.")
            if k > EDICAO.ultimo(fixos):
                raise ValueError("Não dá para pôr um ponto depois do destino.")
        else:
            k = EDICAO.melhor_lugar(p, fixos, primeiro)
        EDICAO.por(k, p, alt)
        adotar_plano(EDICAO.concluir())
        antes = plano["dados"]["fixos"][k - 1]["ident"] if k else plano["dados"].get("origem")
    longe = edicao_rota.afastamento(p, fixos)
    return (f"{nome} entrou na rota depois de {antes}"
            + (f", com {alt} pés." if alt else ", sem altitude.")
            + (f" ATENÇÃO: fica a {longe:.0f} NM dos outros pontos." if longe > OUTRO_LUGAR_NM else ""))


def _acrescentar_aproximacao(corpo):
    icao = str(corpo.get("icao") or "").upper()
    try:
        a = pontos_msfs.guardadas(icao)[int(corpo["aproximacao"])]
        t = corpo.get("transicao")
        trans = None if t is None else a["transicoes"][int(t)]
    except (KeyError, IndexError, TypeError, ValueError):
        raise ValueError("Busque as aproximações de novo.") from None
    if icao != (plano["dados"].get("destino") or "").upper():
        raise ValueError(f"A rota vai para {plano['dados'].get('destino')}: a aproximação tem que ser de lá. "
                         "Para outro aeroporto, acrescente os pontos um a um.")
    pontos = list(trans["pontos"]) if trans else []
    for p in a["pontos"]:
        if pontos and pontos[-1]["nome"] == p["nome"]:      # a transição termina onde a final começa
            pontos[-1] = dict(p, alt=p["alt"] or pontos[-1]["alt"])
        else:
            pontos.append(p)
    with EDICAO.trava:
        novos, ja, tirados = EDICAO.por_aproximacao(pontos, f"{icao} {a['nome']}", proximo_da_rota())
        adotar_plano(EDICAO.concluir())
    return (f"{a['nome']} de {icao}: {novos} pontos entraram na rota"
            + (", a partir do ponto que já estava nela" if ja else "")
            + (f". Saíram {', '.join(tirados)}, que ficavam depois dele" if tirados else "") + ".")


def buscar_aproximacoes(icao):
    """Aproximações do aeroporto, da base do simulador. Devolve {icao, aproximacoes, erro}."""
    icao = re.sub(r"[^A-Z0-9]", "", (icao or "").upper())[:8]
    lista, erro = pontos_msfs.guardadas(icao), None
    if not icao:
        erro = "Digite o código do aeroporto."
    elif not lista and SESSAO["estado"] != "conectado":
        erro = "Conecte ao simulador: as cartas vêm da base de dados dele."
    elif not lista:
        try:
            lista = pontos_msfs.aproximacoes(icao)
            erro = None if lista else f"O simulador não informou nenhuma aproximação para {icao}."
        except pontos_msfs.ErroPontos as ex:
            erro = str(ex)
        except Exception as ex:
            erro = f"Não consegui ler as cartas do simulador: {ex}"
        print(f"{datetime.now():%H:%M:%S} Aproximações de {icao}: {len(lista)} {erro or ''}", flush=True)
    return {"icao": icao, "aproximacoes": lista, "erro": erro}


def mudar_rota(corpo):
    """Pedido da tela Rota. Devolve {ok, mensagem, plano, candidatos?}."""
    resposta = {"ok": False}
    acao = corpo.get("acao")
    try:
        if acao == "alt_auto":
            resposta["mensagem"] = ligar_altitude_automatica(bool(corpo.get("ligado")))
        elif not plano["dados"]:
            raise ValueError("Carregue o plano do SimBrief primeiro.")
        elif acao == "adicionar":
            resposta["mensagem"] = _acrescentar_ponto(corpo, resposta)
        elif acao == "aproximacao":
            resposta["mensagem"] = _acrescentar_aproximacao(corpo)
        elif acao == "restaurar":
            with EDICAO.trava:
                adotar_plano(EDICAO.restaurar())
            resposta["mensagem"] = "A rota voltou a ser a do SimBrief."
        elif acao in ("altitude", "remover"):
            with EDICAO.trava:
                resposta["mensagem"] = _mudar_ponto(acao, corpo)
        else:
            raise ValueError("Pedido desconhecido.")
        resposta["ok"] = True
        registrar("Rota: " + resposta["mensagem"], VERDE)
    except ValueError as ex:
        resposta["mensagem"] = str(ex)
    resposta["plano"] = plano["dados"]
    return resposta


def _mudar_ponto(acao, corpo):
    fixos, k, primeiro = plano["dados"]["fixos"], EDICAO.indice(corpo.get("uid")), proximo_da_rota()
    if k is None:
        raise ValueError("Esse ponto não está mais na rota.")
    nome = fixos[k].get("ident") or "?"
    while 0 < primeiro <= len(fixos) and edicao_rota.ident(fixos[primeiro - 1]) in edicao_rota.NAO_TIRA:
        primeiro -= 1                       # TOC/TOD da perna atual: ainda dá para mudar
    if k < primeiro:
        raise ValueError(f"O avião já passou por {nome}.")
    if acao == "remover":
        if edicao_rota.ident(fixos[k]) in edicao_rota.NAO_TIRA or k >= EDICAO.ultimo(fixos):
            raise ValueError(f"{nome} não pode sair da rota.")
        del EDICAO.itens[k]
        adotar_plano(EDICAO.concluir())
        return f"{nome} saiu da rota."
    alt = edicao_rota.ler_altitude(corpo.get("altitude"))
    n = EDICAO.mudar_altitude(k, alt, bool(corpo.get("adiante")))
    adotar_plano(EDICAO.concluir())
    if alt is None:
        return f"{nome}: " + ("sem altitude." if fixos[k].get("novo") else "altitude do SimBrief de volta.")
    return f"{nome}: {alt} pés" + (f", e mais {n - 1} ponto(s) seguintes no mesmo nível." if n > 1 else ".")


def ligar_altitude_automatica(ligar):
    if ligar and not plano["dados"]:
        raise ValueError("Carregue o plano do SimBrief primeiro.")
    if ligar and PLANO_ESCOLHA["tipo"] != "simbrief":
        raise ValueError("Escolha SimBrief como fonte da rota para usar o ajuste ponto a ponto.")
    ALT_AUTO.update(ligado=ligar, alt=None, ponto=None, situacao="")
    return ("Ajuste da altitude em cada ponto LIGADO: o seletor recebe a altitude do próximo ponto."
            if ligar else "Ajuste da altitude em cada ponto DESLIGADO.")


def mudar_vertical(corpo):
    """Tela Rota: chave de iniciar a subida/descida em cada ponto e o teste do comando."""
    if corpo.get("testar"):
        if SESSAO["estado"] != "conectado":
            return False, "Conecte ao simulador primeiro."
        PEDIDOS["vertical_teste"] = True
        VERTICAL["resultado"] = ""
        return True, "Teste enviado. Acompanhe o resultado aqui."
    if "ligado" not in corpo:
        return False, "Pedido desconhecido."
    if corpo["ligado"] and not VERTICAL["ligado"]:
        PEDIDOS["vertical_agora"] = True        # o laço vê se já há uma altitude para alcançar
        VERTICAL["resultado"] = ""
    VERTICAL["ligado"] = bool(corpo["ligado"])
    msg = ("Subir e descer sozinho em cada ponto: " +
           ("LIGADO. Se o ponto atual já pede outra altitude, começa agora." if VERTICAL["ligado"] else "DESLIGADO."))
    registrar(msg, VERDE if VERTICAL["ligado"] else AMARELO)
    return True, msg


def altitude_do_proximo(d):
    """(altitude, ponto, situação) para o ajuste ponto a ponto. Altitude None = não mexer."""
    if PLANO_ESCOLHA["tipo"] != "simbrief" or not plano["dados"]:
        return None, None, "parado: a fonte da rota não é o SimBrief"
    if not d.get("prox_pelo_plano"):
        return None, None, "parado: avião longe da rota" if d.get("plano_longe") else "esperando a posição do avião"
    fixos = plano["dados"]["fixos"]
    k = next((i for i, f in enumerate(fixos) if f["uid"] == d.get("plano_prox_uid")), None)
    if k is None:
        return None, None, "fim da rota"
    alt, f = edicao_rota.altitude_a_seguir(fixos, k, plano["dados"].get("destino"), d["prox_dist"])
    if alt is None:
        return None, None, "sem mais altitudes até o destino: fica a atual"
    return alt, f, ""


def distancia_ponto_parada(d):
    try:
        return _distancia_ponto_parada(d)
    except Exception:
        return None


def _distancia_ponto_parada(d):
    """Distância até o ponto de parada (ou o último dos N pontos): em linha reta."""
    if PONTO_PARADA["modo"] == "auto" or PONTO_PARADA["lat"] is None:
        return None
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    return distancia_nm(lat, lon, PONTO_PARADA["lat"], PONTO_PARADA["lon"])


def distancia_pelo_pln(d, pln):
    """Distância até o destino pela rota do .PLN: até o próximo fixo + o que falta depois dele."""
    fixos = pln.get("fixos") or []
    if not fixos:
        return None
    prox = (d.get("prox_id") or "").upper()
    if prox and isinstance(d.get("prox_dist"), (int, float)):
        for f in fixos:
            if (f.get("ident") or "").upper() == prox:
                return d["prox_dist"] + f["restante_nm"]
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return distancia_nm(lat, lon, fixos[-1]["lat"], fixos[-1]["lon"])
    return None


def texto(v):
    """Strings do SimConnect chegam como bytes (ex.: b'SBGR')."""
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.split(b"\x00")[0].decode("utf-8", "ignore")
    v = str(v).strip()
    return v or None


# Leituras lentas: cada uma é feita em rodízio, poucas por ciclo, para o
# ciclo ficar curto e a atitude ser lida com frequência.
LEITURAS_LENTAS = [
    ("gps_drives", "GPS_DRIVES_NAV1"),
    ("gps_track", "GPS_WP_DESIRED_TRACK"),
    ("hdg_bruto", "AUTOPILOT_HEADING_LOCK_DIR"),
    ("proa_bruto", "PLANE_HEADING_DEGREES_MAGNETIC"),
    ("trilha_bruto", "GPS_GROUND_MAGNETIC_TRACK"),
    ("alt_alvo", "AUTOPILOT_ALTITUDE_LOCK_VAR"),
    ("ap_bruto", "AUTOPILOT_MASTER"),
    ("stall_bruto", "STALL_WARNING"),
    ("ap_hdg_lock", "AUTOPILOT_HEADING_LOCK"),     # o A400M não usa o MASTER padrão:
    ("ap_alt_lock", "AUTOPILOT_ALTITUDE_LOCK"),    # vários sinais aumentam a chance
    ("ap_nav_lock", "AUTOPILOT_NAV1_LOCK"),        # de perceber o AP desligando
    ("gsi_valido", "HSI_GSI_NEEDLE_VALID"),        # rampa (glideslope do ILS ou glidepath do GPS)
    ("ap_gs_hold", "AUTOPILOT_GLIDESLOPE_HOLD"),   # rampa capturada pelo piloto automático
    ("chao_bruto", "SIM_ON_GROUND"),
    ("ete", "GPS_ETE"),
    ("gs", "GROUND_VELOCITY"),
    ("lat", "PLANE_LATITUDE"),
    ("lon", "PLANE_LONGITUDE"),
    ("prox_dist_m", "GPS_WP_DISTANCE"),
    ("brg_bruto", "GPS_WP_BEARING"),
    ("alvo_dist_m", "GPS_TARGET_DISTANCE"),
    ("destino_bruto", "GPS_APPROACH_AIRPORT_ID"),
    ("prox_bruto", "GPS_WP_NEXT_ID"),
]
LENTAS_POR_CICLO = 3
INI = {"leitor": None}          # leitor das variáveis próprias do avião (A321LR); None nos outros
lento = {"brutos": {}, "posicao": 0, "nav_obs": None}


def atualizar_lentas(aq, todas=False):
    n = len(LEITURAS_LENTAS) if todas else LENTAS_POR_CICLO
    for _ in range(n):
        chave, nome = LEITURAS_LENTAS[lento["posicao"]]
        lento["brutos"][chave] = ler(aq, nome)
        lento["posicao"] = (lento["posicao"] + 1) % len(LEITURAS_LENTAS)
    if INI["leitor"] is not None:
        INI["leitor"].atualizar(todas)
    if todas or not lento["brutos"].get("gps_drives"):
        lento["nav_obs"] = ler_indexada(aq, "NAV_OBS", 1)


def montar_lentas():
    b = lento["brutos"]
    observar_unidade(b.get("proa_bruto"), b.get("trilha_bruto"),
                     b.get("gps_track"), b.get("brg_bruto"))
    if b.get("gps_drives"):
        crs, fonte = de_radianos(b.get("gps_track")), "GPS"
    else:
        crs, fonte = em_graus(lento["nav_obs"]), "NAV1"
    leitor = INI["leitor"]
    vazio = leitor is not None and gps_vazio(b)
    if leitor is not None:
        # o Airbus não usa o OBS do NAV1 para a rota: ou o GPS tem curso, ou não há CRS
        # (seguir o OBS giraria o HDG para um rumo sem sentido)
        crs, fonte = (None, None) if vazio else (de_radianos(b.get("gps_track")), "GPS")
    gs, ete = b.get("gs"), b.get("ete")
    prox_dist, alvo_dist = b.get("prox_dist_m"), b.get("alvo_dist_m")
    ap, chao = b.get("ap_bruto"), b.get("chao_bruto")
    return {
        "crs": crs,
        "fonte": fonte,
        "hdg": em_graus(b.get("hdg_bruto")),
        "proa": de_radianos(b.get("proa_bruto")),
        "trilha": de_radianos(b.get("trilha_bruto")),
        "alt_alvo": b.get("alt_alvo"),
        "ete": ete,
        "destino_id": DESTINO_MANUAL or texto(b.get("destino_bruto")),
        "prox_id": texto(b.get("prox_bruto")),
        "prox_dist": prox_dist / 1852 if isinstance(prox_dist, (int, float)) else None,
        "brg": de_radianos(b.get("brg_bruto")),   # direção até o próximo waypoint
        "gs": gs,
        "lat": b.get("lat"),
        "lon": b.get("lon"),
        "dist_ete": (gs * ete / 3600
                     if gs is not None and ete is not None and ete > 0 and gs > 30
                     else None),
        "dist_alvo": (alvo_dist / 1852
                      if isinstance(alvo_dist, (int, float)) and alvo_dist > 0 else None),
        "ap_bruto": ap,
        "ap": None if ap is None else bool(ap),
        "ap_algum": algum_ap(b) if leitor is None else leitor.ap_ligado(ap),
        "gps_vazio": vazio,
        # modo HDG do piloto automático: True/False, ou None se ainda não foi lido
        "modo_hdg_ap": modo_hdg_do_ap(b),
        "rampa": bool(b.get("gsi_valido")) or bool(b.get("ap_gs_hold")),
        "rampa_capturada": bool(b.get("ap_gs_hold")),
        "stall": None if b.get("stall_bruto") is None else bool(b.get("stall_bruto")),
        "chao": None if chao is None else bool(chao),
    }


def gps_vazio(b):
    """True se o GPS padrão do simulador não tem rota (o avião usa só o computador dele)."""
    dist = b.get("prox_dist_m")
    return not texto(b.get("prox_bruto")) and not (isinstance(dist, (int, float)) and dist > 0)


def modo_hdg_do_ap(b):
    leitor = INI["leitor"]
    if leitor is not None and leitor.ap_ligado(None):
        return leitor.modo_lateral() == "HDG"       # sem certeza do modo: não é HDG
    v = b.get("ap_hdg_lock")
    return v > 0.5 if isinstance(v, (int, float)) else None


AP_VIVO = {"chave": None}       # último sinal de AP visto ligado: é o primeiro a ser relido


def ler_ap_ja(aq):
    """Piloto automático lido agora, fora do rodízio lento (que demorava alguns segundos).
    Enquanto ele está ligado custa uma leitura só. None = sem certeza."""
    leitor, b = INI["leitor"], lento["brutos"]
    nomes = {"ap_bruto": "AUTOPILOT_MASTER", "ap_hdg_lock": "AUTOPILOT_HEADING_LOCK",
             "ap_alt_lock": "AUTOPILOT_ALTITUDE_LOCK", "ap_nav_lock": "AUTOPILOT_NAV1_LOCK"}
    chaves = list(nomes) if leitor is None else ["ap1", "ap2", "ap_bruto"]
    vivo = AP_VIVO["chave"]
    if vivo in chaves:
        chaves.remove(vivo)
        chaves.insert(0, vivo)
    lidos = {}
    for chave in chaves:
        if chave in nomes:
            v = ler(aq, nomes[chave])
            if isinstance(v, (int, float)):
                b[chave] = v
        else:
            v = leitor.ler_ja(chave)
        if isinstance(v, (int, float)):
            lidos[chave] = v
            if v > 0.5:
                AP_VIVO["chave"] = chave
                return True
    # leitura perdida do sinal que estava ligado não pode parecer "desligou"
    return False if lidos and (vivo not in chaves or vivo in lidos) else None


def algum_ap(b):
    """True se qualquer sinal de piloto automático está ligado; None se nenhum foi lido."""
    sinais = [b.get(k) for k in ("ap_bruto", "ap_hdg_lock", "ap_alt_lock", "ap_nav_lock")]
    sinais = [v for v in sinais if isinstance(v, (int, float))]
    if not sinais:
        return None
    return any(v > 0.5 for v in sinais)


LEITURAS_RAPIDAS = ("PLANE_BANK_DEGREES", "PLANE_PITCH_DEGREES", "VERTICAL_SPEED", "ROTATION_VELOCITY_BODY_Z",
                    "ROTATION_VELOCITY_BODY_X", "ACCELERATION_WORLD_Y", "PLANE_ALTITUDE", "ABSOLUTE_TIME",
                    "SIMULATION_RATE", "GPS_WP_DISTANCE", "PLANE_LATITUDE", "PLANE_LONGITUDE")


def adiantar_ciclo(aq, todas):
    """Pede de uma vez tudo o que este ciclo vai ler para decidir a taxa e o HDG."""
    nomes = list(LEITURAS_RAPIDAS)
    n = len(LEITURAS_LENTAS) if todas else LENTAS_POR_CICLO
    nomes += [LEITURAS_LENTAS[(lento["posicao"] + i) % len(LEITURAS_LENTAS)][1] for i in range(n)]
    pedidos = [pedido_de(aq, nome) for nome in dict.fromkeys(nomes)]
    if INI["leitor"] is not None:
        pedidos += INI["leitor"].pedidos_da_vez(todas)
    if (todas or not lento["brutos"].get("gps_drives")) and not desistiu_de("NAV_OBS", 1):
        pedidos.append(pedido_indexado(aq, "NAV_OBS", 1))
    adiantar(pedidos, essenciais=len(LEITURAS_RAPIDAS))


def ler_tudo(aq, forcar_lento=False):
    """
    Leitura rápida (todo ciclo): atitude, velocidades de rotação, VS, taxa.
    Leituras lentas (HDG, CRS, GPS, destino): algumas por ciclo, em rodízio.
    """
    if USAR_WEB:
        atualizar_efb(aq)
    ler_declinacao(aq)
    todas = forcar_lento or not lento["brutos"]
    adiantar_ciclo(aq, todas)       # por último: o que segue usa estas leituras, de até 50 ms atrás
    atualizar_lentas(aq, todas=todas)

    bank_bruto = ler(aq, "PLANE_BANK_DEGREES")
    pitch_bruto = ler(aq, "PLANE_PITCH_DEGREES")
    vs = ler(aq, "VERTICAL_SPEED")
    rot_rolagem = ler(aq, "ROTATION_VELOCITY_BODY_Z") if USAR_ROTACAO else None
    rot_arfagem = ler(aq, "ROTATION_VELOCITY_BODY_X") if USAR_ROTACAO else None
    acel_vert = ler(aq, "ACCELERATION_WORLD_Y") if USAR_ROTACAO else None  # pés/s²
    if REDUZIR_PERTO_WP:  # distância ao waypoint lida todo ciclo (é crítica em 16x)
        lento["brutos"]["prox_dist_m"] = ler(aq, "GPS_WP_DISTANCE")
    if plano_ativo():     # com o plano, a distância sai da posição: também tem que ser a de agora
        for chave, nome in (("lat", "PLANE_LATITUDE"), ("lon", "PLANE_LONGITUDE")):
            valor = ler(aq, nome)
            if valor is not None:
                lento["brutos"][chave] = valor
    if lento["brutos"].get("chao_bruto") is None:   # perdida no rodízio: não espera a próxima volta
        lento["brutos"]["chao_bruto"] = ler(aq, "SIM_ON_GROUND")
    d = montar_lentas()
    d.update({
        "bank": angulo_de_radianos(bank_bruto),
        "pitch": angulo_de_radianos(pitch_bruto),
        "bruto": (bank_bruto, pitch_bruto, vs, d.get("ap_bruto")),
        "rot_bruto": (rot_rolagem, rot_arfagem),
        # velocidade de rotação instantânea, em °/s de voo (vem em rad/s)
        "rot_bank": rotacao_graus_s(rot_rolagem),
        "rot_pitch": rotacao_graus_s(rot_arfagem),
        "acel_bruto": acel_vert,
        # aceleração vertical = quanto a VS está mudando, em fpm por segundo de voo
        "acel_vs": abs(acel_vert) * 60 if isinstance(acel_vert, (int, float)) else None,
        "vs_bruto": vs,
        "alt": ler(aq, "PLANE_ALTITUDE"),
        "tempo_sim": ler(aq, "ABSOLUTE_TIME"),
        "taxa": ler(aq, "SIMULATION_RATE"),
    })
    return d


# ---------------- VS calculada pela altitude ----------------
historico_alt = deque(maxlen=400)


def calcular_vs(d):
    """
    VS em pés/min pela variação da altitude ao longo de JANELA_VS segundos.
    Usa o relógio do simulador (ABSOLUTE_TIME) quando disponível; senão,
    tempo real x taxa da simulação.
    """
    agora = time.time()
    if d["alt"] is None:
        return None
    historico_alt.append((agora, d["tempo_sim"], d["alt"], d["taxa"] or 1))
    # amostra mais recente que tenha pelo menos JANELA_VS segundos
    antiga = None
    for amostra in historico_alt:
        if agora - amostra[0] >= JANELA_VS:
            antiga = amostra
        else:
            break
    if antiga is None:
        return None
    t0_real, t0_sim, alt0, taxa0 = antiga
    dt = None
    if d["tempo_sim"] is not None and t0_sim is not None:
        dt = d["tempo_sim"] - t0_sim
    if not dt or dt <= 0:
        taxa_media = ((d["taxa"] or 1) + taxa0) / 2
        dt = (agora - t0_real) * taxa_media
    if dt <= 0:
        return None
    return (d["alt"] - alt0) / dt * 60


def completar_vs(d):
    bruto = d["vs_bruto"]
    d["vs_fps"] = None if bruto is None else bruto * 60
    d["vs_fpm"] = bruto
    d["vs_calc"] = calcular_vs(d)
    d["vs"] = {"calculada": d["vs_calc"], "fps": d["vs_fps"],
               "fpm": d["vs_fpm"]}.get(FONTE_VS, d["vs_calc"])
    medir_oscilacao(d)
    medir_balanco(d)
    medir_curva(d)
    medir_vertical(d)
    return d


historico_proa = deque(maxlen=400)


def medir_curva(d):
    """
    desvio_rumo: o menor entre |proa - HDG| e |trilha - CRS| (cobre modo HDG
    e modo NAV/GPS, e o vento que faz proa e trilha diferirem).
    giro: quantos graus por segundo de voo a proa está girando.
    """
    desvios = []
    if d["proa"] is not None and d["hdg"] is not None:
        desvios.append(diferenca(d["proa"], d["hdg"]))
    if d["trilha"] is not None and d["crs"] is not None:
        desvios.append(diferenca(d["trilha"], d["crs"]))
    d["desvio_rumo"] = min(desvios) if desvios else None

    agora = time.time()
    if d["proa"] is not None:
        historico_proa.append((agora, d["tempo_sim"], d["proa"], d["taxa"] or 1))
    d["giro"] = None
    amostras = janela(historico_proa, agora, JANELA_ESTAB)
    if amostras is not None:
        t0, ts0, p0, taxa0 = amostras[0]
        t1, ts1, p1, taxa1 = amostras[-1]
        dt = (ts1 - ts0) if (ts0 is not None and ts1 is not None) else None
        if not dt or dt <= 0:
            dt = (t1 - t0) * (taxa0 + taxa1) / 2
        if dt > 0:
            d["giro"] = abs(erro_com_sinal(p1, p0)) / dt


def medir_vertical(d):
    vs = d["vs"]
    if vs is None:
        d["vertical"] = "---"
    elif vs > VS_NIVELADO:
        d["vertical"] = "subindo"
    elif vs < -VS_NIVELADO:
        d["vertical"] = "descendo"
    else:
        d["vertical"] = "nivelado"
    d["desvio_alt"] = None
    if (USAR_ALT_ALVO and d["alt_alvo"] is not None and d["alt"] is not None
            and d["alt_alvo"] > 0):
        d["desvio_alt"] = d["alt_alvo"] - d["alt"]


historico_estab = deque(maxlen=400)


def janela(historico, agora, segundos):
    """
    Leituras que cobrem os últimos `segundos`. Inclui também a última leitura
    anterior à janela, para funcionar mesmo quando o ciclo de leitura é lento
    (ex.: 1 leitura por segundo). Devolve None se ainda não há o suficiente.
    """
    # descarta o que é velho demais para qualquer cálculo
    while historico and agora - historico[0][0] > max(5.0, segundos * 4):
        historico.popleft()
    amostras = [a for a in historico if agora - a[0] <= segundos]
    anteriores = [a for a in historico if agora - a[0] > segundos]
    if anteriores:
        amostras.insert(0, anteriores[-1])
    if len(amostras) < 2 or amostras[-1][0] - amostras[0][0] < segundos * 0.8:
        return None
    return amostras


def pico(valores):
    """
    Maior valor da janela. Com PICO_CONFIRMADO, usa o 2º maior: uma única
    leitura fora da curva não derruba a taxa; oscilação de verdade aparece
    em várias leituras seguidas. Com poucas leituras na janela (ciclo lento) não dá
    para esperar a confirmação: vale o maior.
    """
    if not valores:
        return 0.0
    ordenados = sorted(valores, reverse=True)
    if PICO_CONFIRMADO and len(ordenados) >= 6:      # bank/pitch: 2 valores por leitura
        return ordenados[1]
    return ordenados[0]


class Balanco:
    """Percebe o vai e volta de uma medida: duas viradas seguidas (subiu, desceu, subiu) de
    pelo menos `amplitude`, com no máximo BALANCO_INTERVALO_S de voo entre elas. Curva,
    subida e nivelamento normais viram uma vez só, ou ficam firmes tempo demais entre as viradas."""

    def __init__(self):
        self.limpar()

    def limpar(self):
        self.sentido = 0            # 1 = subindo, -1 = descendo, 0 = ainda não se sabe
        self.alto = self.baixo = None   # extremos (valor, instante) do trecho atual
        self.viradas = []           # [(valor, instante)] das duas últimas viradas
        self.ultimo = None

    def medir(self, valor, t, amplitude):
        """Devolve (menor, maior) enquanto balança; None se está calmo."""
        if self.ultimo is not None and not 0 <= t - self.ultimo <= BALANCO_INTERVALO_S:
            self.limpar()           # voo recarregado, ou buraco grande nas leituras
        self.ultimo = t
        if valor is not None:
            if self.alto is None or valor >= self.alto[0]:
                self.alto = (valor, t)
            if self.baixo is None or valor <= self.baixo[0]:
                self.baixo = (valor, t)
            if self.sentido >= 0 and self.alto[0] - valor >= amplitude:
                self._virar(self.alto if self.sentido else None, -1, valor, t)
            elif self.sentido <= 0 and valor - self.baixo[0] >= amplitude:
                self._virar(self.baixo if self.sentido else None, 1, valor, t)
        if len(self.viradas) < 2:
            return None
        (v1, t1), (v2, t2) = self.viradas
        if t2 - t1 > BALANCO_INTERVALO_S or t - t2 > BALANCO_INTERVALO_S:
            return None
        return min(v1, v2), max(v1, v2)

    def _virar(self, extremo, sentido, valor, t):
        if extremo is not None:
            self.viradas = (self.viradas + [extremo])[-2:]
        self.sentido = sentido
        self.alto = self.baixo = (valor, t)


balancos = {"bank": Balanco(), "pitch": Balanco(), "vs": Balanco()}


def limpar_balancos():
    for b in balancos.values():
        b.limpar()


def medir_balanco(d):
    d["balanco"] = None
    if d["tempo_sim"] is None:
        return
    if d["chao"]:
        limpar_balancos()
        return
    for chave, amplitude, unidade in (("bank", BALANCO_BANK, "°"), ("pitch", BALANCO_PITCH, "°"),
                                      ("vs", BALANCO_VS, " fpm")):
        faixa = balancos[chave].medir(d[chave], d["tempo_sim"], amplitude)
        if faixa and not d["balanco"]:
            nome = "VS" if chave == "vs" else chave
            d["balanco"] = f"balançando: {nome} entre {faixa[0]:.0f} e {faixa[1]:.0f}{unidade}"


def medir_oscilacao(d):
    """
    Na janela de JANELA_ESTAB segundos, em graus por segundo de voo:
      var_*  = MÉDIA da velocidade de rotação (decide se pode SUBIR a taxa)
      pico_* = MAIOR velocidade de rotação  (decide se precisa DESCER)
    As duas também consideram a mudança de bank/pitch entre leituras.
    vs_media = VS média na janela; osc_vs = máx - mín da VS.
    """
    agora = time.time()
    if None not in (d["bank"], d["pitch"], d["vs"]):
        historico_estab.append((agora, d["bank"], d["pitch"], d["vs"],
                                d["tempo_sim"], d["taxa"] or 1,
                                d.get("rot_bank"), d.get("rot_pitch"),
                                d.get("acel_vs")))
    amostras = janela(historico_estab, agora, JANELA_ESTAB)
    if amostras is None:
        for k in ("var_bank", "var_pitch", "pico_bank", "pico_pitch",
                  "osc_vs", "vs_media", "var_vs", "pico_vs"):
            d[k] = None
        return
    # mudança entre leituras seguidas (média e máxima)
    mud_b, mud_p = [], []
    ancora = amostras[0]
    for a1 in amostras[1:]:
        dt = None
        if ancora[4] is not None and a1[4] is not None:
            dt = a1[4] - ancora[4]
        if not dt or dt <= 0:
            dt = (a1[0] - ancora[0]) * (ancora[5] + a1[5]) / 2
        if dt < MIN_DT_VOO:
            continue        # perto demais da anterior: espera juntar mais tempo
        mud_b.append(abs(a1[1] - ancora[1]) / dt)
        mud_p.append(abs(a1[2] - ancora[2]) / dt)
        ancora = a1
    rot_b = [a[6] for a in amostras if a[6] is not None]
    rot_p = [a[7] for a in amostras if a[7] is not None]

    def media(xs):
        return sum(xs) / len(xs) if xs else 0.0

    d["var_bank"] = max(media(mud_b), media(rot_b))
    d["var_pitch"] = max(media(mud_p), media(rot_p))
    d["pico_bank"] = pico(mud_b + rot_b)
    d["pico_pitch"] = pico(mud_p + rot_p)
    vs = [a[3] for a in amostras]
    d["vs_media"] = media(vs)
    d["osc_vs"] = max(vs) - min(vs)
    # quanto a VS mudou por segundo de voo dentro da janela
    t0, t1 = amostras[0], amostras[-1]
    dt = (t1[4] - t0[4]) if (t0[4] is not None and t1[4] is not None) else None
    if not dt or dt <= 0:
        dt = (t1[0] - t0[0]) * (t0[5] + t1[5]) / 2
    pela_janela = d["osc_vs"] / dt if dt and dt > 0 else 0.0
    acel = [a[8] for a in amostras if a[8] is not None]
    d["var_vs"] = max(pela_janela, media(acel))       # média: decide subir a taxa
    d["pico_vs"] = max(pela_janela, pico(acel))      # pico: decide descer


# ---------------- Estabilidade ----------------
def o_que_falta(d):
    """Lista cada critério de 'estável' que NÃO está sendo cumprido agora."""
    falta = []

    def checar(nome, valor, limite, fmt_v="{:.1f}", absoluto=True):
        if valor is None:
            falta.append(f"{nome} sem leitura")
        elif (abs(valor) if absoluto else valor) >= limite:
            falta.append(f"{nome} {fmt_v.format(valor)} (precisa < {limite:g})")

    if EXIGIR_AP and not (d.get("ap_algum") or d["ap"]):
        falta.append("AP desligado")
    if d["chao"] is None:
        falta.append("chão sem leitura")
    elif d["chao"]:
        falta.append("no chão")
    if d["vs"] is None:
        falta.append("VS sem leitura")
    checar("bank", d["bank"], BANK_LIMITE, "{:.0f}")
    checar("rotação média do bank (°/s)", d["var_bank"], VAR_BANK_OK, "{:.2f}")
    checar("rotação média do pitch (°/s)", d["var_pitch"], VAR_PITCH_OK, "{:.2f}")
    checar("pitch", d["pitch"], PITCH_LIMITE, "{:.0f}")
    checar("variação da VS (fpm/s)", d["var_vs"], VAR_VS_OK, "{:.0f}")
    return falta


def esta_estavel(d):
    return not o_que_falta(d)


def sem_leitura(d):
    return None in (d["bank"], d["pitch"], d["chao"])


def motivo_instavel(d):
    """Devolve o motivo da instabilidade, ou None se não está instável.
    "sem dados" só sai se o que foi lido não mostra nenhum outro problema."""
    def passou(chave, limite):
        return d.get(chave) is not None and abs(d[chave]) > limite

    if EXIGIR_AP and not (d.get("ap_algum") or d["ap"]) and not sem_leitura(d):
        return "AP desligado"
    if d["chao"]:
        return "no chão"
    if passou("bank", BANK_LIMITE):
        return f"bank {d['bank']:.0f}° (atitude anormal)"
    if passou("pico_bank", VAR_BANK_RUIM):
        return f"bank mudando {d['pico_bank']:.1f}°/s"
    if passou("pico_pitch", VAR_PITCH_RUIM):
        return f"pitch mudando {d['pico_pitch']:.1f}°/s"
    if passou("pitch", PITCH_LIMITE):
        return f"pitch {d['pitch']:.0f}° (atitude anormal)"
    if passou("vs_media", VS_LIMITE):
        return f"VS {d['vs_media']:.0f} fpm (acima do limite de segurança)"
    if passou("pico_vs", VAR_VS_RUIM):
        return f"VS mudando {d['pico_vs']:.0f} fpm/s"
    if d.get("balanco"):
        return d["balanco"]
    return "sem dados" if sem_leitura(d) else None


def motivo_da_taxa(d):
    """O motivo que derruba a taxa: como motivo_instavel, sem a falha curta de leitura."""
    motivo = motivo_instavel(d)
    return None if motivo == "sem dados" and d.get("falha_tolerada") else motivo


def tolerar_falha(d, e, agora):
    """Uma travadinha do simulador esvazia algumas leituras por um instante. Marca em
    d["falha_tolerada"] se dá para manter a taxa: só por LEITURA_TOLERANCIA_S e só se o avião
    estava estável na última leitura completa. Devolve um aviso para registrar, ou None."""
    d["falha_tolerada"] = False
    if not sem_leitura(d):
        desde, avisou = e["sem_dados_desde"], e["sem_dados_avisado"]
        e["sem_dados_desde"], e["sem_dados_avisado"] = None, False
        e["estavel_antes"] = esta_estavel(d)
        return f"Leitura do simulador de volta após {agora - desde:.0f} s." if avisou else None
    if e["sem_dados_desde"] is None:
        e["sem_dados_desde"] = agora
        print(f"{datetime.now():%H:%M:%S} leitura vazia: bank={d['bank']} pitch={d['pitch']} chao={d['chao']} "
              f"taxa={d['taxa']} ciclo={e.get('ciclo') or 0:.2f}s estavel_antes={e['estavel_antes']}", flush=True)
    falta = agora - e["sem_dados_desde"]
    d["falha_tolerada"] = bool(e["estavel_antes"]) and falta < LEITURA_TOLERANCIA_S
    if falta >= LEITURA_TOLERANCIA_S and not e["sem_dados_avisado"]:
        e["sem_dados_avisado"] = True
        return (f"O simulador não responde às leituras há {falta:.0f} s. Se não voltar, "
                "desconecte e conecte de novo na tela Voo.")
    return None


def detalhe_instabilidade(d):
    """Valores no momento da queda, para conferir se a oscilação era real."""
    def f(v, casas=1):
        return "---" if v is None else f"{v:.{casas}f}"
    rb, rp = d.get("rot_bruto", (None, None))
    return (f"bank {f(d.get('bank'))}° rot {f(d.get('rot_bank'), 2)}°/s "
            f"(bruto {f(rb, 4)}) média {f(d.get('var_bank'), 2)} pico {f(d.get('pico_bank'), 2)} | "
            f"pitch {f(d.get('pitch'))}° rot {f(d.get('rot_pitch'), 2)} pico {f(d.get('pico_pitch'), 2)} | "
            f"VS pico {f(d.get('pico_vs'), 0)} | taxa {f(d.get('taxa'), 0)}x")


def tempo_para_subir(taxa):
    """Segundos de estabilidade exigidos na taxa atual antes do próximo degrau."""
    taxa = taxa or 1
    for t in sorted(TEMPO_ESTAVEL_POR_TAXA, reverse=True):
        if taxa >= t:
            return TEMPO_ESTAVEL_POR_TAXA[t]
    return TEMPO_ESTAVEL_PARA_SUBIR


# ---------------- Knob de HDG ----------------
LIMITE_GIRO_S = 6.0             # tempo máximo girando o knob de HDG de uma vez


def girar_ate(aq, inc, dec, alvo, max_rodadas=60, parar=None):
    """
    Gira o knob de HDG (INC/DEC) até chegar no alvo, conferindo a cada rodada.
    O passo por clique não é fixo (pode acelerar), então o ajuste é feito
    por realimentação. Devolve (hdg_final, cliques_dados).
    """
    if INI["leitor"] is not None:
        # A321LR: escreve direto no knob do avião; se o HDG não acompanhar, tenta os cliques
        final = INI["leitor"].girar_hdg(alvo, lambda: em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR")))
        if final is not None:
            return final, 1
    cliques = 0
    atual = em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR"))
    inicio, sem_progresso = time.time(), 0
    for _ in range(max_rodadas):
        if atual is None:
            break
        # não segura o programa: para ao desconectar/fechar, no limite de tempo
        # ou se o knob não está respondendo
        if PARAR.is_set() or DESCONECTAR.is_set() or time.time() - inicio > LIMITE_GIRO_S:
            break
        if parar is not None and parar():
            break
        erro = erro_com_sinal(alvo, atual)
        if abs(erro) <= PRECISAO:
            break
        n = 1 if abs(erro) < 5 else min(5, int(abs(erro) / 2))
        clicar = inc if erro > 0 else dec
        for _ in range(n):
            clicar()
            cliques += 1
            time.sleep(0.1)
        time.sleep(0.4)
        novo = em_graus(ler(aq, "AUTOPILOT_HEADING_LOCK_DIR"))
        if novo is None:
            break
        if n == 1 and abs(erro_com_sinal(alvo, novo)) >= abs(erro):
            atual = novo
            break
        sem_progresso = sem_progresso + 1 if abs(erro_com_sinal(alvo, novo)) >= abs(erro) else 0
        atual = novo
        if sem_progresso >= 3:
            break
    return atual, cliques


def tempo_ate_wp(d):
    """Segundos de voo até o próximo waypoint (None se não dá para calcular)."""
    if d.get("prox_dist") is None or not d.get("gs") or d["gs"] < 30:
        return None
    return d["prox_dist"] / d["gs"] * 3600


def raio_da_curva(gs):
    """Raio (NM) da curva a BANK_CURVA graus de inclinação, na velocidade gs (nós)."""
    if not isinstance(gs, (int, float)) or gs < 30:
        return 0.0
    return (gs * 0.514444) ** 2 / (9.80665 * math.tan(math.radians(BANK_CURVA))) / 1852


def antecipacao_da_curva(gs, graus):
    """NM antes do waypoint em que o avião começa a virar (curva por dentro, sem passar do ponto)."""
    return raio_da_curva(gs) * math.tan(math.radians(min(abs(graus), CURVA_MAX_CALC) / 2))


def tempo_ate_curva(d):
    """Segundos de voo até o INÍCIO da curva do próximo waypoint (None se não dá para calcular).
    Na fonte GPS o curso seguinte não é conhecido: supõe uma curva de CURVA_SUPOSTA graus."""
    t_wp = tempo_ate_wp(d)
    if t_wp is None:
        return None
    graus = d.get("curva_graus")
    antes = antecipacao_da_curva(d["gs"], CURVA_SUPOSTA if graus is None else graus)
    return max(0.0, t_wp - antes / d["gs"] * 3600)


def perto_do_waypoint(d, e):
    """True do trecho antes da curva até ela terminar: a taxa fica em TAXA_PERTO_WP.
    A antecedência cresce com a taxa (REACAO_TAXA_S reais) e, depois de reduzir, não volta atrás
    só porque a taxa ficou menor. Passado o waypoint, espera o avião acabar de virar."""
    agora = time.time()
    taxa = d.get("taxa") or 1
    dt = min(1.0, agora - e.get("perto_visto", agora)) * taxa       # s de voo desde o último ciclo
    e["perto_visto"] = agora
    if not REDUZIR_PERTO_WP or d.get("chao"):
        e["wp_margem"] = e["saindo_curva"] = None
        e["wp_visto"] = d.get("prox_id")
        return False
    wp = d.get("prox_id")
    if wp != e.get("wp_visto"):
        if e.get("wp_visto") and wp and e.get("wp_margem"):
            e["saindo_curva"] = {"total": 0.0, "firme": 0.0}
        e["wp_visto"], e["wp_margem"] = wp, None

    saindo = e.get("saindo_curva")
    if saindo:
        saindo["total"] += dt
        reto = d.get("bank") is not None and abs(d["bank"]) < 5
        if e.get("modo") == "auto" and e.get("em_modo_hdg"):
            alinhado = (None in (d.get("proa"), d.get("hdg"), e.get("alvo_hdg"))
                        or (diferenca(d["proa"], d["hdg"]) <= CURVA_TERMINOU        # avião no HDG e
                            and diferenca(d["hdg"], e["alvo_hdg"]) <= CURVA_TERMINOU))   # knob no alvo
        else:
            alinhado = None in (d.get("trilha"), d.get("crs")) or diferenca(d["trilha"], d["crs"]) <= CURVA_ALINHADA
        saindo["firme"] = saindo["firme"] + dt if reto and alinhado else 0.0
        if saindo["firme"] >= CURVA_FIRME_S or saindo["total"] >= CURVA_ESPERA_MAX_S:
            saindo = e["saindo_curva"] = None

    t = tempo_ate_curva(d)
    margem = max(TEMPO_ANTES_WP, REACAO_TAXA_S * taxa)
    if t is None:
        e["wp_margem"] = None
    elif t < margem:
        e["wp_margem"] = max(margem, e.get("wp_margem") or 0)
    elif e.get("wp_margem") and t > 1.5 * e["wp_margem"]:
        # a distância pulou: o GPS já passou para o ponto seguinte (o nome é lido depois)
        e["wp_margem"] = None
        saindo = e["saindo_curva"] = {"total": 0.0, "firme": 0.0}
    return bool(saindo or e.get("wp_margem"))


def calcular_hdg_alvo(d, e):
    """
    HDG = CRS + interceptação - deriva.
    - interceptação: se o waypoint está à esquerda da rota, o avião está à
      direita dela, então vira para a esquerda (e vice-versa).
    - deriva: diferença entre trilha e proa (efeito do vento).
    Preenche d["alvo_det"] com as partes do cálculo, para o painel.
    """
    virando = d.get("crs_curva") is not None        # curva do waypoint começou: já usa a perna seguinte
    crs = d["crs_curva"] if virando else d["crs"]
    intercepto = deriva = 0.0
    if CORRIGIR_DESVIO:
        # deriva do vento, suavizada; só mede com asas quase niveladas
        if (d.get("trilha") is not None and d.get("proa") is not None
                and d.get("bank") is not None and abs(d["bank"]) < 5):
            medida = erro_com_sinal(d["trilha"], d["proa"])
            if abs(medida) < 30:
                ant = e.get("deriva")
                e["deriva"] = medida if ant is None else ant + 0.2 * (medida - ant)
        deriva = e.get("deriva") or 0.0
        t_wp = tempo_ate_wp(d)
        # ainda virando para a perna nova: interceptar agora atrasaria a curva
        virando = virando or bool(e.get("saindo_curva") and d.get("trilha") is not None
                                  and diferenca(d["trilha"], crs) > CURVA_ALINHADA)
        if not virando and d.get("brg") is not None and (t_wp is None or t_wp > SEM_INTERCEPTO_ULTIMOS_S):
            desvio_ang = erro_com_sinal(d["brg"], crs)
            intercepto = max(-MAX_INTERCEPTO, min(MAX_INTERCEPTO,
                                                  GANHO_INTERCEPTO * desvio_ang))
    alvo = round(crs + intercepto - deriva) % 360
    d["alvo_det"] = (crs, intercepto, deriva, alvo)
    return alvo


def taxa_maxima_para(nome_aviao):
    """Escolhe a taxa máxima pelo nome do avião (TITLE / ATC_MODEL)."""
    nome = (nome_aviao or "").upper()
    for trecho, taxa in TAXA_MAXIMA_POR_AVIAO.items():
        if trecho.upper() in nome:
            return taxa
    return TAXA_MAXIMA_PADRAO


def reconhecer_aviao(aq, sm, e):
    """Confere qual é o avião (ao conectar e a cada 10 s: dá para trocar de avião sem
    reconectar). Ajusta a taxa máxima e liga a leitura própria do A321LR."""
    global TAXA_ALTA
    titulo = texto(ler(aq, "TITLE"))
    if "titulo_visto" in e and (not titulo or titulo == e["titulo_visto"]):
        return
    nome = " ".join(filter(None, (titulo, texto(ler(aq, "ATC_MODEL")))))
    e["titulo_visto"] = titulo
    e["aviao"] = titulo or nome or None
    TAXA_ALTA = taxa_maxima_para(nome)
    INI["leitor"] = None
    if ini.e_inibuilds(nome):
        INI["leitor"] = ini.Leitor(sm)
    lento["brutos"].clear()                 # leituras do avião anterior não valem
    limpar_balancos()
    SEM_RESPOSTA.clear()
    e["ap_armado"], e["ap_visto_desde"] = False, None
    if e.get("comandos") is not None:
        e["comandos"].trocar_aviao(nome)
        e["vertical"].trocar_aviao(nome)
    SESSAO.update(aviao=e["aviao"], mensagem=f"Conectado: {e['aviao'] or 'avião não identificado'}")
    registrar(f"Avião: {e['aviao'] or 'não identificado'} -> máximo {TAXA_ALTA}x.", VERDE)
    if INI["leitor"] is not None:
        registrar("Airbus iniBuilds: lendo o piloto automático pelas variáveis do próprio avião.", VERDE)
    print(f"Avião: TITLE={titulo!r} nome={nome!r} leitura iniBuilds={INI['leitor'] is not None}", flush=True)


def anotar_ap(d, e):
    """A321LR: grava no flightbag.log cada mudança dos sinais do piloto automático
    (junto com os sinais padrão), para corrigir sem precisar de outro diagnóstico."""
    if INI["leitor"] is None:
        return
    b = lento["brutos"]
    atual = (dict(INI["leitor"].valores),
             {k: b.get(k) for k in ("ap_bruto", "ap_hdg_lock", "ap_alt_lock", "ap_nav_lock", "gps_drives")},
             {"gps_vazio": d.get("gps_vazio"), "wp": d.get("prox_id")})
    if atual != e.get("ap_anotado"):
        e["ap_anotado"] = atual
        print(f"{datetime.now():%H:%M:%S} A321LR {atual[0]} | padrão {atual[1]} | {atual[2]}", flush=True)


def texto_ap(d):
    """Estado do piloto automático para a tela Voo."""
    ligado = d.get("ap_algum")
    if INI["leitor"] is not None:
        return INI["leitor"].descricao(ligado)
    return None if ligado is None else ("LIGADO" if ligado else "DESLIGADO")


# ---------------- Painel na tela ----------------
if not SEM_JANELA:
    os.system("")  # ativa cores/ANSI no terminal do Windows
VERDE, AMARELO, VERMELHO, CINZA, NEGRITO, RESET = (
    "\033[92m", "\033[93m", "\033[91m", "\033[90m", "\033[1m", "\033[0m")

eventos = deque(maxlen=12)


MUDANCA = threading.Condition()  # acorda as telas abertas quando algo muda
CONTADOR = {"n": 0}


def avisar_mudanca():
    """Avisa as telas (empurrão): sem isso, desconectado, nada é enviado."""
    with MUDANCA:
        CONTADOR["n"] += 1
        MUDANCA.notify_all()


def registrar(msg, cor=""):
    eventos.append(f"{CINZA}{datetime.now():%H:%M:%S}{RESET}  {cor}{msg}{RESET}")
    avisar_mudanca()


def fmt(v, sufixo="°", casas=1, largura=7):
    return f"{v:{largura}.{casas}f}{sufixo}" if v is not None else " " * (largura - 3) + "---"


def sim_nao(v):
    return "---" if v is None else ("sim" if v else "não")


def desenhar(e, d, leituras):
    L = []
    L.append(f"{NEGRITO}=== Piloto auxiliar: HDG = CRS + aceleração ==={RESET}")
    atalho = f" ou {ATALHO_GLOBAL.upper()} no simulador" if e["atalho_ativo"] else ""
    if ULTIMO.get("endereco_web"):
        L.append(f" {VERDE}Tablet: {ULTIMO['endereco_web']}{RESET}")
    L.append(f" {CINZA}P = pausar/retomar aceleração{atalho}   |   M = taxa manual/automática"
             f"   |   D = despausar o simulador"
             f"   |   H = HDG automático"
             f"   |   Ctrl+C = sair{RESET}")
    L.append("")
    ok = d["crs"] is not None and d["hdg"] is not None
    status = f"{VERDE}conectado{RESET}" if ok else f"{VERMELHO}sem dados{RESET}"
    ciclo = e.get("ciclo")
    txt_ciclo = f"{ciclo:.2f}s" if ciclo else "---"
    cor_ciclo = AMARELO if ciclo and ciclo > 0.6 else ""
    L.append(f" Simulador : {status}   leituras: {leituras}   "
             f"ciclo de leitura: {cor_ciclo}{txt_ciclo}{RESET}")
    L.append("")

    # --- HDG ---
    L.append(f"{NEGRITO} HDG / CRS{RESET}")
    L.append(f"   CRS  ({d['fonte'] or '---':<4}) : {fmt(d['crs'])}")
    L.append(f"   HDG bug     : {fmt(d['hdg'])}")
    L.append(f"   Proa atual  : {fmt(d['proa'])}")
    det = d.get("alvo_det")
    if ok and det:
        crs_v, icp, der, alvo_v = det
        no_alvo = diferenca(d["hdg"], alvo_v) <= max(PRECISAO, ZONA_MORTA_HDG if CORRIGIR_DESVIO else 0)
        L.append(f"   HDG alvo    : {(VERDE if no_alvo else AMARELO)}{alvo_v:6.0f}°{RESET}"
                 f"   = CRS {crs_v:.0f}° {icp:+.0f}° interceptação {-der:+.1f}° vento")
        brg = d.get("brg")
        L.append(f"   {CINZA}Rota        : direção ao WP {fmt(brg, '°', 0).strip()} x CRS "
                 f"{crs_v:.0f}°   |   trilha {fmt(d.get('trilha'), '°', 0).strip()} "
                 f"x proa {fmt(d.get('proa'), '°', 0).strip()}{RESET}")
    else:
        L.append(f"   HDG alvo    : {fmt(None)}")
    if e["modo"] == "auto":
        txt = "HDG corrige vento e desvio" if CORRIGIR_DESVIO else "HDG segue o CRS"
        L.append(f"   Modo        : {VERDE}AUTOMÁTICO{RESET} ({txt})")
    else:
        partes = []
        if RETOMAR_APOS_S:
            falta = max(0, RETOMAR_APOS_S - (time.time() - e.get("manual_desde", 0)))
            partes.append(f"volta em {falta:.0f}s se você não mexer")
        if RETOMAR_QUANDO_CRS_MUDAR:
            partes.append("ou na próxima perna")
        partes.append("H = voltar agora")
        L.append(f"   Modo        : {AMARELO}MANUAL{RESET} ({', '.join(partes)})")
    L.append("")

    # --- Aceleração ---
    L.append(f"{NEGRITO} ACELERAÇÃO{RESET}")
    taxa = d["taxa"]
    cor_taxa = VERDE if taxa and taxa >= TAXA_ALTA else (AMARELO if taxa and taxa > 1 else "")
    L.append(f"   Taxa atual  : {cor_taxa}{(f'{taxa:g}x' if taxa is not None else '---')}{RESET}"
             f"   (máximo {TAXA_ALTA}x para {e.get('aviao') or 'avião não identificado'})")
    L.append(f"   Bank        : {fmt(d['bank'])}      (curva é permitida; limite de segurança {BANK_LIMITE}°)")
    L.append(f"   Pitch       : {fmt(d['pitch'])}      (subida/descida é permitida; limite de segurança {PITCH_LIMITE}°)")
    L.append(f"   VS          : agora {fmt(d['vs'], ' fpm', 0).strip()}   média "
             f"{fmt(d.get('vs_media'), ' fpm', 0).strip()}   (subir/descer é permitido; "
             f"limite de segurança {VS_LIMITE})")
    L.append(f"   {CINZA}VS opções   : calculada={fmt(d['vs_calc'], '', 0).strip()}  "
             f"fps={fmt(d['vs_fps'], '', 0).strip()}  fpm={fmt(d['vs_fpm'], '', 1).strip()}"
             f"  alt={fmt(d['alt'], ' ft', 0).strip()}{RESET}")
    def cor_var(v, ok, ruim):
        if v is None:
            return ""
        return VERDE if v < ok else (VERMELHO if v > ruim else AMARELO)
    def cor_ok(v, ok):
        return "" if v is None else (VERDE if v < ok else AMARELO)

    def cor_ruim(v, ruim):
        return "" if v is None else (VERMELHO if v > ruim else VERDE)
    L.append(f"   Rot. bank   : média {cor_ok(d['var_bank'], VAR_BANK_OK)}"
             f"{fmt(d['var_bank'], '°/s', 2).strip()}{RESET} (sobe < {VAR_BANK_OK})   "
             f"pico {cor_ruim(d['pico_bank'], VAR_BANK_RUIM)}"
             f"{fmt(d['pico_bank'], '°/s', 2).strip()}{RESET} (desce > {VAR_BANK_RUIM})")
    L.append(f"   Rot. pitch  : média {cor_ok(d['var_pitch'], VAR_PITCH_OK)}"
             f"{fmt(d['var_pitch'], '°/s', 2).strip()}{RESET} (sobe < {VAR_PITCH_OK})   "
             f"pico {cor_ruim(d['pico_pitch'], VAR_PITCH_RUIM)}"
             f"{fmt(d['pico_pitch'], '°/s', 2).strip()}{RESET} (desce > {VAR_PITCH_RUIM})")
    L.append(f"   Var. VS     : média {cor_ok(d.get('var_vs'), VAR_VS_OK)}"
             f"{fmt(d.get('var_vs'), ' fpm/s', 0).strip()}{RESET} (sobe < {VAR_VS_OK})   "
             f"pico {cor_ruim(d.get('pico_vs'), VAR_VS_RUIM)}"
             f"{fmt(d.get('pico_vs'), ' fpm/s', 0).strip()}{RESET} (desce > {VAR_VS_RUIM})")
    # --- vertical ---
    cor_v = VERDE if d["vertical"] == "nivelado" else AMARELO
    linha_v = f"   Vertical    : {cor_v}{d['vertical'].upper()}{RESET}"
    if d["desvio_alt"] is not None:
        ok_alt = abs(d["desvio_alt"]) < ALT_ALVO_OK
        linha_v += (f"   alt. AP {d['alt_alvo']:.0f} ft "
                    f"({(VERDE if ok_alt else AMARELO)}{d['desvio_alt']:+.0f} ft{RESET}, "
                    f"aceita ±{ALT_ALVO_OK})")
    elif USAR_ALT_ALVO:
        linha_v += f"   {CINZA}(altitude do AP não disponível){RESET}"
    L.append(linha_v)
    # --- curva ---
    em_curva = d["giro"] is not None and d["giro"] >= GIRO_OK
    reto = (d["giro"] is not None and d["giro"] < GIRO_OK
            and d["desvio_rumo"] is not None and d["desvio_rumo"] < RUMO_OK)
    estado_c = (f"{CINZA}medindo...{RESET}" if d["giro"] is None else
                f"{VERDE}RETO NO CURSO{RESET}" if reto else
                f"{AMARELO}EM CURVA{RESET}" if em_curva else
                f"{AMARELO}FORA DO CURSO{RESET}" if d["desvio_rumo"] is not None else "---")
    L.append(f"   Curva (info): {estado_c}   giro {fmt(d['giro'], '°/s', 2).strip()} "
             f"(< {GIRO_OK})   desvio {fmt(d['desvio_rumo'], '°', 1).strip()} (< {RUMO_OK}°)")
    L.append(f"   {CINZA}Rumos       : proa {fmt(d['proa'], '°', 0).strip()} x HDG "
             f"{fmt(d['hdg'], '°', 0).strip()}   |   trilha {fmt(d['trilha'], '°', 0).strip()} "
             f"x CRS {fmt(d['crs'], '°', 0).strip()}{RESET}")
    L.append(f"   AP ligado   : {sim_nao(d.get('ap_algum'))}{'   (obrigatório)' if EXIGIR_AP else ''}"
             + (f"   {VERMELHO}{NEGRITO}<< AP DESLIGOU! >>{RESET}" if ALARME_AP['ativo'] else "")
             + (f"   {VERMELHO}{NEGRITO}<< STALL! >>{RESET}" if ALARME_STALL['ativo'] else ""))
    xtk = ALARME_ROTA["xtk"]
    if xtk is not None:
        L.append(f"   Fora da rota: {abs(xtk):.1f} NM à {'direita' if xtk > 0 else 'esquerda'}"
                 + (f"   {VERMELHO}{NEGRITO}<< DESVIO GRANDE! >>{RESET}" if ALARME_ROTA['ativo'] else ""))
    L.append(f"   No chão     : {sim_nao(d['chao'])}")
    b, pt, v, a = d["bruto"]
    L.append(f"   {CINZA}Bruto       : bank={b!r}  pitch={pt!r}  VS={v!r}  AP={a!r}{RESET}")
    if UNIDADE_ANGULOS == "auto":
        uni = ("GRAUS (detectado: chegou " + f"{_unidade['detectado_em']:.1f})"
               if _unidade["graus"] else "radianos (padrão; muda sozinho se vier em graus)")
    else:
        uni = f"{UNIDADE_ANGULOS} (fixado em UNIDADE_ANGULOS)"
    L.append(f"   {CINZA}Ângulos     : {uni}{RESET}")
    rr, rp = d.get("rot_bruto", (None, None))
    L.append(f"   {CINZA}Rotação     : rolagem {fmt(d.get('rot_bank'), '°/s', 2).strip()}  "
             f"arfagem {fmt(d.get('rot_pitch'), '°/s', 2).strip()}   "
             f"(bruto {rr!r} / {rp!r})   acel. vertical {d.get('acel_bruto')!r} ft/s²{RESET}")
    motivo = motivo_da_taxa(d)
    if TAXA_MANUAL["sim"]:
        L.append(f"   Situação    : {AMARELO}{NEGRITO}TAXA MANUAL{RESET} "
                 f"(o script não muda a taxa — aperte M ou o botão TAXA para o automático)")
    elif e["pausado"]:
        L.append(f"   Situação    : {AMARELO}{NEGRITO}PAUSADO{RESET} "
                 f"(não mexo na taxa — aperte P ou o botão ▶ ACELERAR)")
    elif motivo:
        L.append(f"   Situação    : {VERMELHO}INSTÁVEL{RESET} ({motivo})")
    elif esta_estavel(d):
        seg = time.time() - e["estavel_desde"] if e["estavel_desde"] else 0
        taxa_atual = d["taxa"] or 1
        lim = e.get("limite") or TAXA_ALTA
        if taxa_atual >= lim:
            prox = (f"no limite de {lim}x perto do waypoint" if e.get("perto_wp")
                    else f"no máximo ({lim}x)")
        else:
            prox = (f"sobe para {taxa_atual * 2:g}x após "
                    f"{tempo_para_subir(taxa_atual):g}s estável em {taxa_atual:g}x")
        L.append(f"   Situação    : {VERDE}ESTÁVEL{RESET} há {seg:.1f}s ({prox})")
    else:
        L.append(f"   Situação    : {AMARELO}INTERMEDIÁRIA{RESET} (mantém a taxa)")
        for item in o_que_falta(d):
            L.append(f"     {AMARELO}falta: {item}{RESET}")
    if e["preparando_curva"]:
        L.append(f"   {AMARELO}Reduzindo para {TAXA_CURVA}x antes de girar o HDG...{RESET}")
    L.append("")

    L.append(f"{NEGRITO} CHEGADA{RESET}")
    dist = d["dist_destino"]
    if e["chegada_feita"]:
        L.append(f"   {VERDE}Chegada ({e.get('chegada_motivo') or 'destino'}): menu aberto, aceleração parada.{RESET}")
    nome = d["destino_id"] or "(não informado pelo GPS)"
    L.append(f"   Destino final: {NEGRITO}{nome}{RESET}")
    if dist is not None:
        cor_d = AMARELO if dist < DISTANCIA_MENU_NM * 1.5 else ""
        L.append(f"   Distância    : {cor_d}{NEGRITO}{dist:.1f} NM{RESET}   "
                 f"(fonte: {d['fonte_dist']})   "
                 + (f"para no sinal de rampa (ou a {DISTANCIA_RESERVA_NM} NM)" if CHEGADA_POR_RAMPA
                    else f"abre o menu a {DISTANCIA_MENU_NM} NM"))
    else:
        L.append(f"   Distância    : ---   (fonte: {d['fonte_dist']} sem dados)")

    def nm(v):
        return f"{v:.1f} NM" if v is not None else "---"
    coord_txt = (nm(d["dist_coord"]) if DESTINO_LAT is not None
                 else "preencha DESTINO_LAT/LON")
    L.append(f"   {CINZA}Fontes       : coordenadas={coord_txt}  |  "
             f"ete={nm(d['dist_ete'])}  |  alvo={nm(d['dist_alvo'])}{RESET}")
    lat_txt = f"{d['lat']:.4f}" if isinstance(d["lat"], (int, float)) else "---"
    lon_txt = f"{d['lon']:.4f}" if isinstance(d["lon"], (int, float)) else "---"
    L.append(f"   {CINZA}Posição      : lat {lat_txt}  lon {lon_txt}{RESET}")
    if d["prox_id"] or d["prox_dist"] is not None:
        pd_txt = f"{d['prox_dist']:.1f} NM" if d["prox_dist"] is not None else "---"
        t_wp, t_curva = tempo_ate_wp(d), tempo_ate_curva(d)
        t_txt = f" ({t_wp:.0f}s de voo)" if t_wp is not None else ""
        if e.get("perto_wp"):
            L.append(f"   {AMARELO}Próximo WP   : {d['prox_id'] or '---'} a {pd_txt}{t_txt}"
                     f"  -> limitado a {TAXA_PERTO_WP}x para a curva{RESET}")
        else:
            L.append(f"   Próximo WP   : {d['prox_id'] or '---'} a {pd_txt}{t_txt}"
                     f"   {CINZA}(curva em {t_curva or 0:.0f}s; limita a {TAXA_PERTO_WP}x "
                     f"{max(TEMPO_ANTES_WP, REACAO_TAXA_S * (d['taxa'] or 1)):.0f}s antes){RESET}")
    L.append("")

    L.append(f"{NEGRITO} EVENTOS / COMANDOS{RESET}")
    L.extend(f"   {x}" for x in eventos)
    if not eventos:
        L.append(f"   {CINZA}(nenhum ainda){RESET}")

    texto_painel = "\n".join(L)
    ULTIMO["painel"] = texto_painel        # a janela mostra o mesmo painel
    ULTIMO["pausado"] = e.get("pausado", False)
    if PAINEL_NO_TERMINAL and not SEM_JANELA:
        print("\033[H\033[J" + texto_painel, flush=True)


# ---------------- ESC direto na janela do simulador ----------------
ESC_PROPRIO_ATE = {"t": 0.0}    # ESC enviado pelo script: não confundir com o do jogador


def achar_janela_simulador():
    """Procura a janela do Flight Simulator. Devolve (hwnd, título) ou (None, None)."""
    if os.name != "nt":
        return None, None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    achadas = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cada(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "flight simulator" in buf.value.lower():
                    achadas.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cada, 0)
    # prefere a janela do próprio jogo a, por exemplo, uma aba de navegador
    achadas.sort(key=lambda a: not a[1].lower().startswith("microsoft flight simulator"))
    return achadas[0] if achadas else (None, None)


def apertar_esc_no_simulador():
    """
    Traz a janela do simulador para a frente e aperta ESC nela.
    Devolve (ok, mensagem).
    """
    ESC_PROPRIO_ATE["t"] = time.time() + 1.5
    hwnd, titulo = achar_janela_simulador()
    if hwnd:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        VK_MENU, VK_ESCAPE, SCAN_ESC, KEYUP = 0x12, 0x1B, 0x01, 0x0002
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                 # restaura se minimizada
        # o Windows só deixa trocar o foco depois de uma tecla: um ALT rápido resolve
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_MENU, 0, KEYUP, 0)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.4)
        if user32.GetForegroundWindow() != hwnd:
            return False, f"não consegui trazer '{titulo}' para a frente"
        user32.keybd_event(VK_ESCAPE, SCAN_ESC, 0, 0)  # ESC com código de varredura
        time.sleep(0.05)
        user32.keybd_event(VK_ESCAPE, SCAN_ESC, KEYUP, 0)
        return True, f"ESC enviado para '{titulo}'"
    if keyboard is not None:
        keyboard.send("esc")
        return True, "janela do simulador não encontrada; ESC enviado para a janela em foco"
    return False, "janela do simulador não encontrada e biblioteca keyboard ausente"


# ---------------- Resposta automática ao ATC ----------------
_relogio_sim = {"valor": None, "mudou": 0.0}


def simulacao_correndo():
    """True se o relógio do simulador está andando. Com o menu aberto (ESC) ou em pausa ele para,
    e aí o Enter apertaria um botão do menu."""
    agora = time.time()
    valor = (ULTIMO.get("d") or {}).get("tempo_sim")
    if valor is None or _relogio_sim["valor"] is None:     # primeira leitura: ainda não dá para saber
        _relogio_sim["valor"] = valor
        return False
    if valor != _relogio_sim["valor"]:
        _relogio_sim.update(valor=valor, mudou=agora)
    return agora - _relogio_sim["mudou"] < 2.5 and agora > ESC_PROPRIO_ATE["t"] + 5


ATC = atc_msfs.VigiaATC(
    ligado=lambda: ATC_AUTO and SESSAO["estado"] == "conectado",
    voando=simulacao_correndo,
    no_ar=lambda: (ULTIMO.get("d") or {}).get("chao") is False,
    espera=lambda: ATC_ESPERA_S,
    na_frente=lambda: atc_msfs.simulador_na_frente(achar_janela_simulador),
    enter=atc_msfs.apertar_enter,
    avisar=lambda texto, cor: registrar(texto, {"ok": VERDE, "meio": AMARELO, "ruim": VERMELHO}[cor]))
# sem a barra do MSFS 2024, manda o evento antigo do simulador
ATC.falha_janela = lambda: PEDIDOS["acoes"].append("atc_janela")


# ---------------- Interface ----------------
INTERFACE = "web"               # "web" = abre a interface (janela própria com pywebview, ou navegador)
                                # "terminal" = não abre nada; use o endereço no navegador/tablet
CONECTAR_AO_ABRIR = False       # True = conecta ao simulador assim que o programa abre
PAINEL_NO_TERMINAL = True       # o terminal também mostra o painel (a tela Painel mostra o mesmo)
ARQUIVO_AJUSTES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "ajustes_piloto.json")
PARAR = threading.Event()       # avisa o programa inteiro para encerrar
CONECTAR = threading.Event()     # pedido de conexão ao simulador (interface)
DESCONECTAR = threading.Event()  # pedido para parar e desconectar
SESSAO = {"estado": "desconectado", "mensagem": "Prepare o voo e conecte ao simulador.",
          "desde": None, "aviao": None}
# plano escolhido antes de conectar: "simbrief", "pln" (arquivo), "destino" (ICAO) ou "gps"
PLANO_ESCOLHA = {"tipo": "gps", "arquivo": None, "destino": None, "versao": 0}
PEDIDOS = {"despausar": False, "hdg_auto": False, "alternar_pausa": False, "alternar_manual": False,
           "acoes": [], "taxa_passos": [],
           "vertical_teste": False, "vertical_agora": False,
           "altitude": []}   # altitude: (pés, hPa) pedidos pela tela; taxa_passos: "mais"/"menos" (botões, só na taxa manual)
# comandos de cabine que o tablet pode mandar (nome no tablet -> evento do simulador, texto)
ACOES_CABINE = {
    "autobrake_mais": ("INCREASE_AUTOBRAKE_CONTROL", "autobrake +1"),
    "autobrake_menos": ("DECREASE_AUTOBRAKE_CONTROL", "autobrake -1"),
    "spoiler_armar": ("SPOILERS_ARM_ON", "ground spoilers ARMADOS"),
    "spoiler_desarmar": ("SPOILERS_ARM_OFF", "ground spoilers desarmados"),
    "atc_janela": ("ATC", "janela de ATC abrir/fechar"),
}
for _n in range(1, 10):
    ACOES_CABINE[f"atc_{_n}"] = (f"ATC_MENU_{_n}", f"ATC opção {_n}")
ACOES_CABINE["atc_0"] = ("ATC_MENU_0", "ATC opção 0")
TAXA_MANUAL = {"sim": False}
AJUSTE_VISTO = {"alt": None, "qnh": None, "std": None}   # altitude selecionada e altímetro lidos do avião
ALARME_AP = {"ativo": False, "desde": None, "pausou": False}
ALARME_STALL = {"ativo": False, "desde": None, "ultimo": None}
ALARME_ROTA = {"ativo": False, "desde": None, "xtk": None, "lado": None, "silenciado": False,
               "pausou": False}


def limite_por_desvio(xtk):
    """Taxa máxima conforme a distância da rota, em frações do limite do alarme:
    até 25%: livre | 25–50%: 4x | 50–75%: 2x | acima de 75%: 1x."""
    if not REDUZIR_POR_DESVIO or not isinstance(xtk, (int, float)) or DESVIO_ALARME_NM <= 0:
        return None
    f = abs(xtk) / DESVIO_ALARME_NM
    if f < 0.25:
        return None
    if f < 0.5:
        return 4
    if f < 0.75:
        return 2
    return 1


def desvio_lateral(d):
    """Distância (NM) do avião até a linha da perna atual: + = à direita da rota."""
    if d.get("prox_pelo_plano"):
        return d.get("xtk_plano")
    if INI["leitor"] is not None:           # A321LR: o GPS do simulador não segue a rota do avião
        return None
    dist, brg, crs = d.get("prox_dist"), d.get("brg"), d.get("crs")
    if not all(isinstance(v, (int, float)) for v in (dist, brg, crs)):
        return None
    dif = (brg - crs + 540) % 360 - 180          # o waypoint está à direita => avião à esquerda
    if abs(dif) > 90:                              # já passou do waypoint: não vale para esta perna
        return None
    return -dist * math.sin(math.radians(dif))


def bipar():
    """Três bipes no PC (Windows), sem travar o script."""
    def tocar():
        try:
            import winsound
            for _ in range(3):
                winsound.Beep(1200, 250)
                time.sleep(0.12)
        except Exception:
            print("\a", end="", flush=True)
    threading.Thread(target=tocar, daemon=True).start()    # True = o script não acelera nem desacelera (você controla a taxa)  # pedidos da janela para o laço principal
ULTIMO = {"d": None}            # últimas leituras, para a janela mostrar

TAXAS = (1, 2, 4, 8, 16, 32)
# (grupo, variável, rótulo, passo ou lista de valores, mínimo, máximo, medida ao vivo)
AJUSTAVEIS = [
    ("Bank (rolagem)", "VAR_BANK_OK", "Média máx. para subir a taxa (°/s)", 0.1, 0, 20, "var_bank"),
    ("Bank (rolagem)", "VAR_BANK_RUIM", "Pico para descer a 1x (°/s)", 0.1, 0, 30, "pico_bank"),
    ("Bank (rolagem)", "BALANCO_BANK", "Balanço para descer a 1x (° de um lado ao outro)", 1, 3, 90, None),
    ("Pitch (arfagem)", "VAR_PITCH_OK", "Média máx. para subir a taxa (°/s)", 0.1, 0, 20, "var_pitch"),
    ("Pitch (arfagem)", "VAR_PITCH_RUIM", "Pico para descer a 1x (°/s)", 0.1, 0, 30, "pico_pitch"),
    ("Pitch (arfagem)", "BALANCO_PITCH", "Balanço para descer a 1x (° de um extremo ao outro)", 0.5, 1, 45, None),
    ("VS (velocidade vertical)", "VAR_VS_OK", "Média máx. para subir a taxa (fpm/s)", 10, 0, 2000, "var_vs"),
    ("VS (velocidade vertical)", "VAR_VS_RUIM", "Pico para descer a 1x (fpm/s)", 10, 0, 5000, "pico_vs"),
    ("VS (velocidade vertical)", "BALANCO_VS", "Balanço para descer a 1x (fpm de um extremo ao outro)", 100, 300, 10000, None),
    ("Medição", "JANELA_ESTAB", "Janela de medição (s)", 0.1, 0.3, 10, None),
    ("Aceleração", "TAXA_ALTA", "Taxa máxima deste avião (x)", TAXAS, 1, 32, "taxa"),
    ("Aceleração", "TEMPO_ESTAVEL_POR_TAXA[1]", "Estável em 1x antes de subir (s)", 0.5, 0, 60, None),
    ("Aceleração", "TEMPO_ESTAVEL_POR_TAXA[2]", "Estável em 2x antes de subir (s)", 0.5, 0, 60, None),
    ("Aceleração", "TEMPO_ESTAVEL_POR_TAXA[4]", "Estável em 4x antes de subir (s)", 0.5, 0, 60, None),
    ("Aceleração", "TEMPO_ESTAVEL_POR_TAXA[8]", "Estável em 8x antes de subir (s)", 0.5, 0, 60, None),
    ("Rota (modo HDG)", "GANHO_INTERCEPTO", "Ganho da interceptação", 0.5, 0, 20, None),
    ("Rota (modo HDG)", "MAX_INTERCEPTO", "Interceptação máxima (°)", 5, 0, 90, None),
    ("Rota (modo HDG)", "ZONA_MORTA_HDG", "Só gira o HDG acima de (°)", 0.5, 0, 20, None),
    ("Rota (modo HDG)", "TOLERANCIA_JOGADOR", "Conta como ajuste seu acima de (°)", 1, 1, 30, None),
    ("Rota (modo HDG)", "RETOMAR_APOS_S", "Volta ao automático após (s, 0 = nunca)", 10, 0, 3600, None),
    ("Rota (modo HDG)", "CURVA_REDUZIR", "Reduz antes de curvas maiores que (°)", 1, 3, 90, None),
    ("Rota (modo HDG)", "TAXA_CURVA", "Taxa máxima durante a curva (x)", TAXAS, 1, 32, None),
    ("Rota (modo HDG)", "TEMPO_ANTES_WP", "Reduz a taxa X s de voo antes da curva", 10, 0, 900, "t_wp"),
    ("Rota (modo HDG)", "REACAO_TAXA_S", "Antecedência mínima em segundos reais", 1, 0, 60, None),
    ("Rota (modo HDG)", "TAXA_PERTO_WP", "Taxa máxima perto do waypoint (x)", TAXAS, 1, 32, None),
    ("Chegada", "DISTANCIA_MENU_NM", "Abre o menu a X NM do destino (sem rampa)", 1, 0, 500, "dist_destino"),
    ("Chegada", "PONTO_PARADA_NM", "Para a X NM do ponto de parada escolhido", 0.5, 0, 50, None),
    ("Chegada", "RAMPA_DIST_MAX_NM", "Aceita o sinal de rampa a menos de (NM)", 5, 5, 200, None),
    ("Chegada", "DISTANCIA_RESERVA_NM", "Sem sinal de rampa, para a (NM)", 1, 0, 100, None),
    ("ATC", "ATC_ESPERA_S", "Espera antes de responder ao ATC (s)", 1, 0, 30, None),
    ("Altímetro", "STD_ALTITUDE_FT", "Altímetro em STD acima de (pés)", 500,
     altitude_qnh.STD_MIN, altitude_qnh.STD_MAX, None),
    ("Altímetro", "QNH_ALTITUDE_FT", "Na descida, QNH do destino abaixo de (pés)", 500,
     altitude_qnh.STD_MIN, altitude_qnh.STD_MAX, None),
    ("Segurança", "AP_CONFIRMA_S", "AP desligado: confirma por (s) antes de pausar", 0.1, 0, 2, None),
    ("Segurança", "AP_SILENCIO_PERTO_NM", "AP desligado: sem alarme nem pausa a menos de (NM) do destino", 1, 0, 100, None),
    ("Segurança", "SUBIR_DESCER_ALTURA_FT", "Subir/descer sozinho: só acima de (pés do solo)", 100, 500, 10000, None),
    ("Segurança", "AP_PAUSAR_ALTURA_FT", "AP desligado: não pausa abaixo de (pés do solo)", 100, 0, 10000, None),
    ("Segurança", "DESVIO_ALARME_NM", "Alarme se sair da rota mais de (NM)", 0.5, 0.2, 50, None),
    ("Segurança", "DESVIO_PAUSA_S", "Pausa o MSFS após X s de alarme de rota", 10, 10, 3600, None),
]
BOOLEANOS = [
    ("Altímetro", "STD_AUTO", "Na subida, passar o altímetro para STD sozinho"),
    ("Altímetro", "QNH_AUTO", "Na descida, voltar sozinho ao QNH do destino"),
    ("ATC", "ATC_AUTO", "Responder sozinho ao ATC do simulador"),
    ("Chegada", "CHEGADA_POR_RAMPA", "Parar quando o sinal de rampa (vertical path) chegar"),
    ("Rota (modo HDG)", "SO_EM_MODO_HDG", "Só mexer no HDG com o AP no modo HDG"),
    ("Rota (modo HDG)", "CORRIGIR_DESVIO", "Corrigir vento e desvio da rota"),
    ("Rota (modo HDG)", "REDUZIR_ANTES_DA_CURVA", "Reduzir a taxa antes de girar o HDG numa curva"),
    ("Rota (modo HDG)", "REDUZIR_PERTO_WP", "Reduzir a taxa perto do waypoint"),
    ("Aceleração", "EXIGIR_AP", "Só acelerar com o piloto automático ligado"),
    ("Segurança", "VERIFICAR_AP", "Alarme se o piloto automático desligar"),
    ("Segurança", "AP_PAUSAR", "Pausar o MSFS se o piloto automático desligar"),
    ("Segurança", "VERIFICAR_ROTA", "Alarme se desviar muito da rota"),
    ("Segurança", "VERIFICAR_STALL", "Alarme de stall (desce para 1x)"),
    ("Segurança", "REDUZIR_POR_DESVIO", "Reduzir a taxa conforme o desvio da rota"),
    ("Segurança", "DESVIO_PAUSAR", "Pausar o MSFS se o desvio continuar"),
]
NAO_SALVAR = {"TAXA_ALTA"}      # depende do avião: vem de TAXA_MAXIMA_POR_AVIAO


def obter(nome):
    if "[" in nome:
        base, chave = nome[:-1].split("[")
        return globals()[base].get(int(chave))
    return globals()[nome]


def definir(nome, valor):
    if "[" in nome:
        base, chave = nome[:-1].split("[")
        globals()[base][int(chave)] = valor
    else:
        globals()[nome] = valor


PADROES = {n[1]: obter(n[1]) for n in AJUSTAVEIS}
PADROES.update({b[1]: obter(b[1]) for b in BOOLEANOS})


def carregar_ajustes():
    """Lê ajustes_piloto.json (se existir) e aplica por cima dos padrões."""
    try:
        with open(ARQUIVO_AJUSTES, encoding="utf-8") as f:
            dados = json.load(f)
    except FileNotFoundError:
        return 0
    except Exception as ex:
        print(f"Não consegui ler {ARQUIVO_AJUSTES}: {ex}")
        return 0
    aplicados = 0
    for nome, valor in dados.items():
        if nome in PADROES and nome not in NAO_SALVAR:
            definir(nome, valor)
            aplicados += 1
    if dados.get("simbrief_usuario"):
        globals()["SIMBRIEF_USUARIO"] = dados["simbrief_usuario"]
    for nome, chave in (("AISWEB_CHAVE", "aisweb_chave"), ("AISWEB_SENHA", "aisweb_senha"),
                        ("CARTO_CHAVE", "carto_chave")):
        if dados.get(chave):
            globals()[nome] = dados[chave]
    if isinstance(dados.get("marcas_potencia"), dict):
        MARCAS_POTENCIA.update(dados["marcas_potencia"])
    if isinstance(dados.get("comandos_verticais"), dict):
        COMANDOS_VERTICAIS.update(dados["comandos_verticais"])
    if isinstance(dados.get("plano_escolha"), dict):
        pe = dados["plano_escolha"]
        if pe.get("tipo") in ("simbrief", "pln", "destino", "gps"):
            PLANO_ESCOLHA.update(tipo=pe["tipo"], arquivo=pe.get("arquivo"), destino=pe.get("destino"))
    if "taxa_manual" in dados:
        TAXA_MANUAL["sim"] = bool(dados["taxa_manual"])
    if "coleta_tablet" in dados:
        globals()["USAR_WEB"] = bool(dados["coleta_tablet"])
    return aplicados


def salvar_ajustes():
    dados = {n: obter(n) for n in PADROES if n not in NAO_SALVAR}
    dados["simbrief_usuario"] = globals().get("SIMBRIEF_USUARIO", "")
    dados["aisweb_chave"] = globals().get("AISWEB_CHAVE", "")
    dados["aisweb_senha"] = globals().get("AISWEB_SENHA", "")
    dados["carto_chave"] = globals().get("CARTO_CHAVE", "")
    dados["coleta_tablet"] = bool(globals().get("USAR_WEB", True))
    dados["taxa_manual"] = bool(TAXA_MANUAL["sim"])
    dados["marcas_potencia"] = MARCAS_POTENCIA
    dados["comandos_verticais"] = COMANDOS_VERTICAIS
    dados["plano_escolha"] = {k: PLANO_ESCOLHA[k] for k in ("tipo", "arquivo", "destino")}
    with open(ARQUIVO_AJUSTES, "w", encoding="utf-8") as f:
        json.dump(dados, f, indent=2, ensure_ascii=False)


def converter(texto_valor, item):
    """Texto do campo -> número válido (aceita vírgula). Devolve None se inválido."""
    _, nome, _, passo, minimo, maximo, _ = item
    try:
        v = float(str(texto_valor).replace(",", "."))
    except ValueError:
        return None
    if not (minimo <= v <= maximo):
        return None
    padrao = PADROES[nome]
    if isinstance(passo, tuple) or (isinstance(padrao, int) and not isinstance(padrao, bool)
                                    and float(v).is_integer()):
        v = int(v)
    return v


def numero_txt(v):
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)




# ---------------- Tablet (página web na rede local) ----------------
USAR_WEB = True                 # abre o painel do tablet em http://IP-do-PC:PORTA_WEB
PORTA_WEB = 8765
SIMBRIEF_USUARIO = ""           # seu usuário (Navigraph Alias) do SimBrief; também dá
                                # para digitar no próprio tablet, na aba Plano
CARTO_CHAVE = ""                # opcional: chave grátis dos mapas CARTO (carto.com/basemaps/apikey);
                                # sem ela o tablet usa mapas da Esri e do OpenStreetMap
AISWEB_CHAVE = ""               # cartas brasileiras: API KEY e API PASS da AISWEB (grátis,
AISWEB_SENHA = ""               # pedidas ao DECEA em aisweb.decea.mil.br/?i=publicacoes&p=api);
                                # também dá para digitar no tablet, na aba Cartas
ARQUIVO_PAGINA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "painel_tablet.html")

# Informações do "tablet" lidas do simulador (em rodízio, 2 por ciclo)
LEITURAS_EFB = [
    ("vento_vel", "AMBIENT_WIND_VELOCITY"),        # nós
    ("vento_dir", "AMBIENT_WIND_DIRECTION"),       # graus
    ("temp", "AMBIENT_TEMPERATURE"),               # °C
    ("visib", "AMBIENT_VISIBILITY"),               # metros
    ("pressao", "SEA_LEVEL_PRESSURE"),             # hPa
    ("precip", "AMBIENT_PRECIP_STATE"),            # 2 nada, 4 chuva, 8 neve
    ("comb_gal", "FUEL_TOTAL_QUANTITY"),           # galões
    ("comb_lb", "FUEL_TOTAL_QUANTITY_WEIGHT"),     # libras
    ("peso_lb", "TOTAL_WEIGHT"),                   # libras
    ("ias", "AIRSPEED_INDICATED"),                 # nós
    ("tas", "AIRSPEED_TRUE"),                      # nós
    ("alt_ind", "INDICATED_ALTITUDE"),             # pés
    ("hora_local", "LOCAL_TIME"),                  # s desde meia-noite
    ("autothrottle", "AUTOTHROTTLE_ACTIVE"),
    ("autobrake", "AUTO_BRAKE_SWITCH_CB"),
    ("spoiler_armado", "SPOILERS_ARMED"),
    ("gps_ant_id", "GPS_WP_PREV_ID"),              # plano do GPS do avião (sem SimBrief)
    ("gps_ant_lat", "GPS_WP_PREV_LAT"),
    ("gps_ant_lon", "GPS_WP_PREV_LON"),
    ("gps_prox_lat", "GPS_WP_NEXT_LAT"),
    ("gps_prox_lon", "GPS_WP_NEXT_LON"),
    ("gps_prox_alt", "GPS_WP_NEXT_ALT"),           # metros
    ("gps_indice", "GPS_FLIGHT_PLAN_WP_INDEX"),
    ("gps_total", "GPS_FLIGHT_PLAN_WP_COUNT"),
    ("hora_zulu", "ZULU_TIME"),
    ("dia_zulu", "ZULU_DAY_OF_MONTH"),
    ("mes_zulu", "ZULU_MONTH_OF_YEAR"),
    ("ano_zulu", "ZULU_YEAR"),
    ("tq_esq", "FUEL_TANK_LEFT_MAIN_QUANTITY"),    # galões
    ("tq_dir", "FUEL_TANK_RIGHT_MAIN_QUANTITY"),
    ("tq_centro", "FUEL_TANK_CENTER_QUANTITY"),
    ("tq_aux_esq", "FUEL_TANK_LEFT_AUX_QUANTITY"),
    ("tq_aux_dir", "FUEL_TANK_RIGHT_AUX_QUANTITY"),
    ("cap_esq", "FUEL_TANK_LEFT_MAIN_CAPACITY"),
    ("cap_dir", "FUEL_TANK_RIGHT_MAIN_CAPACITY"),
    ("cap_centro", "FUEL_TANK_CENTER_CAPACITY"),
    ("cap_aux_esq", "FUEL_TANK_LEFT_AUX_CAPACITY"),
    ("cap_aux_dir", "FUEL_TANK_RIGHT_AUX_CAPACITY"),
    ("cap_total", "FUEL_TOTAL_CAPACITY"),
    ("motores", "NUMBER_OF_ENGINES"),
]
TANQUES = [("tq_esq", "cap_esq", "Asa esquerda"), ("tq_dir", "cap_dir", "Asa direita"),
           ("tq_centro", "cap_centro", "Central"), ("tq_aux_esq", "cap_aux_esq", "Auxiliar esq."),
           ("tq_aux_dir", "cap_aux_dir", "Auxiliar dir.")]
EFB_POR_CICLO = 2
efb = {"brutos": {}, "posicao": 0, "com1": None, "nav1": None, "ciclos": 0, "fluxo": {},
       "motor": {}, "motor_vez": 1}
# posições de manete marcadas pelo usuário, por avião: {"A400M": {"TOGA": 100.0, "MCL": 85.0}}
MARCAS_POTENCIA = {}
NOMES_POSICAO = ("TOGA", "MCT/FLEX", "MCL", "IDLE")


def atualizar_efb(aq):
    adiantar([pedido_de(aq, LEITURAS_EFB[(efb["posicao"] + i) % len(LEITURAS_EFB)][1])
              for i in range(EFB_POR_CICLO)])
    for _ in range(EFB_POR_CICLO):
        chave, nome = LEITURAS_EFB[efb["posicao"]]
        efb["brutos"][chave] = ler(aq, nome)
        efb["posicao"] = (efb["posicao"] + 1) % len(LEITURAS_EFB)
    efb["ciclos"] += 1
    if efb["ciclos"] % 20 == 1:            # frequências mudam pouco
        efb["com1"] = ler_indexada(aq, "COM_ACTIVE_FREQUENCY", 1)
        efb["nav1"] = ler_indexada(aq, "NAV_ACTIVE_FREQUENCY", 1)
    if efb["ciclos"] % 10 == 5:            # consumo por motor (galões/hora)
        n = efb["brutos"].get("motores")
        n = int(n) if isinstance(n, (int, float)) and 0 < n <= 4 else 1
        for i in range(1, n + 1):
            efb["fluxo"][i] = ler_indexada(aq, "ENG_FUEL_FLOW_GPH", i)
    if efb["ciclos"] % 2 == 0:             # potência: um motor por vez (manete, N1, torque)
        n = efb["brutos"].get("motores")
        n = int(n) if isinstance(n, (int, float)) and 0 < n <= 4 else 1
        i = efb["motor_vez"] if efb["motor_vez"] <= n else 1
        adiantar([pedido_indexado(aq, nome, i) for nome in
                  ("GENERAL_ENG_THROTTLE_LEVER_POSITION", "TURB_ENG_N1", "ENG_TORQUE_PERCENT")
                  if not desistiu_de(nome, i)])
        efb["motor"][i] = {
            "manete": ler_indexada(aq, "GENERAL_ENG_THROTTLE_LEVER_POSITION", i),
            "n1": ler_indexada(aq, "TURB_ENG_N1", i),
            "torque": ler_indexada(aq, "ENG_TORQUE_PERCENT", i),
        }
        for velho in [k for k in efb["motor"] if k > n]:
            del efb["motor"][velho]
        efb["motor_vez"] = i % n + 1


def chave_aviao():
    nome = ((ULTIMO.get("e") or {}).get("aviao") or "avião").upper()
    for curto in ("A400M", "172", "SKYHAWK"):
        if curto in nome:
            return curto
    return nome[:40]


def _pct(v):
    """Valores em porcentagem (a biblioteca já entrega 0–100)."""
    return v if isinstance(v, (int, float)) else None


def valor_cabine(chave, chave_ini=None):
    """Leitura padrão, ou a do próprio avião quando ela está ligada (A321LR)."""
    padrao = efb["brutos"].get(chave)
    leitor = INI["leitor"]
    proprio = leitor.valores.get(chave_ini or chave) if leitor is not None else None
    return proprio if proprio else padrao


def dados_potencia():
    """Manetes, N1 e torque por motor + o nome da posição (pela calibração do usuário)."""
    motores = []
    for i in sorted(efb["motor"]):
        m = efb["motor"][i]
        motores.append({"motor": i, "manete": _pct(m.get("manete")), "n1": _pct(m.get("n1")),
                        "torque": _pct(m.get("torque"))})
    manetes = [m["manete"] for m in motores if isinstance(m["manete"], (int, float))]
    media = sum(manetes) / len(manetes) if manetes else None
    marcas = MARCAS_POTENCIA.get(chave_aviao(), {})
    posicao = None
    if media is not None:
        if media < -1:
            posicao = "REVERSO"
        elif marcas:
            nome, valor = min(marcas.items(), key=lambda kv: abs(kv[1] - media))
            if abs(valor - media) <= 2.5:
                posicao = nome
            else:
                acima = [k for k, v in marcas.items() if v > media]
                abaixo = [k for k, v in marcas.items() if v < media]
                if acima and abaixo:
                    a = min(acima, key=lambda k: marcas[k])
                    b = max(abaixo, key=lambda k: marcas[k])
                    posicao = f"entre {b} e {a}"
                elif acima:
                    posicao = f"abaixo de {min(acima, key=lambda k: marcas[k])}"
                else:
                    posicao = f"acima de {max(abaixo, key=lambda k: marcas[k])}"
    at = valor_cabine("autothrottle", "athr")
    return {"motores": motores, "media": media, "posicao": posicao, "marcas": marcas,
            "aviao": chave_aviao(),
            "autothrottle": bool(at) if isinstance(at, (int, float)) else None}


def marcar_potencia(nome):
    """Guarda a posição atual da manete com o nome dado (ou apaga as marcas)."""
    chave = chave_aviao()
    if nome == "apagar":
        MARCAS_POTENCIA.pop(chave, None)
        return True, "Marcas apagadas"
    if nome not in NOMES_POSICAO:
        return False, "Posição desconhecida"
    media = dados_potencia()["media"]
    if media is None:
        return False, "Ainda não li as manetes. Espere uns segundos."
    MARCAS_POTENCIA.setdefault(chave, {})[nome] = round(media, 1)
    return True, f"{nome} marcado em {media:.0f}% para {chave}"


def dados_combustivel():
    """Tanques (galões), consumo total (galões/hora) e autonomia (s de voo)."""
    b = efb["brutos"]
    tanques = []
    for q, c, nome in TANQUES:
        qtd, cap = b.get(q), b.get(c)
        if isinstance(cap, (int, float)) and cap > 0.1:
            tanques.append({"nome": nome, "gal": qtd if isinstance(qtd, (int, float)) else None,
                            "cap": cap})
    fluxos = [v for v in efb["fluxo"].values() if isinstance(v, (int, float)) and v >= 0]
    fluxo = sum(fluxos) if fluxos else None
    total = b.get("comb_gal")
    autonomia = (total / fluxo * 3600 if isinstance(total, (int, float)) and fluxo and fluxo > 0.05
                 else None)
    return {"tanques": tanques, "fluxo_gph": fluxo, "autonomia_s": autonomia,
            "cap_total": b.get("cap_total")}


def frequencia_mhz(v):
    if not isinstance(v, (int, float)) or v <= 0:
        return None
    if v > 1e5:                 # veio em Hz
        return v / 1e6
    if v > 1000:                # veio em kHz
        return v / 1000
    return v


def hora_txt(seg):
    if not isinstance(seg, (int, float)):
        return None
    seg = int(seg) % 86400
    return f"{seg // 3600:02d}:{seg % 3600 // 60:02d}"


def posicao_graus(lat, lon):
    """Latitude/longitude em graus (a biblioteca pode entregar em radianos)."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None, None
    if abs(lat) <= math.pi / 2 and abs(lon) <= math.pi and not angulos_em_graus():
        # valores pequenos demais para graus fora do golfo da Guiné: radianos
        if abs(math.degrees(lat)) > 1.6 or abs(math.degrees(lon)) > 3.2:
            return math.degrees(lat), math.degrees(lon)
    return lat, lon


def ponto_a_frente(lat, lon, rumo_graus, dist_nm):
    """Ponto a dist_nm na direção rumo_graus (círculo máximo)."""
    R = 3440.065
    d = dist_nm / R
    b = math.radians(rumo_graus)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


# ---- Plano de voo (SimBrief) ----
plano = {"dados": None, "erro": None, "momento": 0.0, "indice": 0}


def baixar_url(url, tempo=12):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "PilotoAuxiliarMSFS/1.0"})
    with urllib.request.urlopen(req, timeout=tempo) as r:
        return r.read()


def carregar_plano_simbrief(usuario):
    """Baixa o último plano (OFP) do SimBrief do usuário e resume o que o tablet usa."""
    import urllib.parse
    import xml.etree.ElementTree as ET
    import urllib.error
    usuario = usuario.strip()
    # número = Pilot ID (Account Settings do SimBrief); texto = nome de usuário
    campo = "userid" if usuario.isdigit() else "username"
    url = (f"https://www.simbrief.com/api/xml.fetcher.php?{campo}="
           + urllib.parse.quote(usuario))
    try:
        corpo = baixar_url(url)
    except urllib.error.HTTPError as ex:
        corpo = ex.read() or b""            # o SimBrief explica o erro no corpo (XML)
        if not corpo:
            raise
    raiz = ET.fromstring(corpo)
    status = (raiz.findtext("fetch/status") or "").strip()
    if status and status.lower() != "success":
        traducoes = {
            "unknown userid": "usuário ou Pilot ID não encontrado no SimBrief. Confira o nome "
                              "em Account Settings, ou use o Pilot ID (número)",
            "unknown username": "usuário não encontrado no SimBrief. Confira o nome em "
                                "Account Settings, ou use o Pilot ID (número)",
            "no flight plan": "essa conta ainda não tem plano gerado. Gere um no SimBrief "
                              "(Generate Flight)",
        }
        for trecho, texto in traducoes.items():
            if trecho in status.lower():
                raise RuntimeError(f"{texto} [{status}]")
        raise RuntimeError(f"o SimBrief respondeu: {status}")

    def t(caminho, padrao=None):
        el = raiz.find(caminho)
        return el.text.strip() if el is not None and el.text else padrao

    def n(caminho):
        try:
            return float(t(caminho))
        except (TypeError, ValueError):
            return None

    if raiz.find("origin") is None:
        raise ValueError(t("fetch/status", "SimBrief não devolveu um plano"))
    fixos = []
    for f in raiz.findall("navlog/fix"):
        def g(tag):
            el = f.find(tag)
            return el.text.strip() if el is not None and el.text else None

        def gn(tag):
            try:
                return float(g(tag))
            except (TypeError, ValueError):
                return None
        fixos.append({"ident": g("ident"), "nome": g("name"), "tipo": g("type"),
                      "lat": gn("pos_lat"), "lon": gn("pos_long"),
                      "alt": gn("altitude_feet"), "rumo": gn("track_mag"),
                      "perna_nm": gn("distance"), "tempo_total_s": gn("time_total"),
                      "via": g("via_airway"), "vento_dir": gn("wind_dir"),
                      "vento_kt": gn("wind_spd"), "oat": gn("oat")})
    # distância restante (pela rota) a partir de cada fixo até o destino
    restante = 0.0
    for f in reversed(fixos):
        f["restante_nm"] = restante
        restante += f["perna_nm"] or 0.0
    unidade = (t("params/units", "kgs") or "kgs").lower()
    return {
        "origem": t("origin/icao_code"), "origem_nome": t("origin/name"),
        "origem_lat": n("origin/pos_lat"), "origem_lon": n("origin/pos_long"),
        "destino": t("destination/icao_code"), "destino_nome": t("destination/name"),
        "destino_lat": n("destination/pos_lat"), "destino_lon": n("destination/pos_long"),
        "alternado": t("alternate/icao_code"),
        "rota": t("general/route"), "nivel": t("general/initial_altitude"),
        "voo": (t("general/icao_airline") or "") + (t("general/flight_number") or ""),
        "aeronave": t("aircraft/name") or t("aircraft/icaocode"),
        "distancia_nm": n("general/route_distance") or n("general/air_distance"),
        "tempo_voo_s": n("times/est_time_enroute"),
        "unidade": "kg" if "kg" in unidade else "lb",
        "comb_rampa": n("fuel/plan_ramp"), "comb_decolagem": n("fuel/plan_takeoff"),
        "comb_pouso": n("fuel/plan_landing"), "comb_reserva": n("fuel/reserve"),
        "zfw": n("weights/est_zfw"), "tow": n("weights/est_tow"), "lw": n("weights/est_ldw"),
        "pax": n("weights/pax_count"), "carga": n("weights/cargo"),
        "metar_origem": t("weather/orig_metar"), "metar_destino": t("weather/dest_metar"),
        "elev_origem": n("origin/elevation"), "elev_destino": n("destination/elevation"),
        "tlr": efbd.extrair_tlr(raiz),
        "fixos": fixos,
    }


def obter_plano(forcar=False):
    usuario = SIMBRIEF_USUARIO
    if not usuario:
        plano.update(dados=None, erro="Informe seu usuário do SimBrief.")
        return plano
    if forcar or (plano["dados"] is None and time.time() - plano["momento"] > 60):
        plano["momento"] = time.time()
        try:
            novo, perdidas = EDICAO.abrir(carregar_plano_simbrief(usuario))
            adotar_plano(novo)
            plano["erro"] = None
            if perdidas:
                registrar("Plano novo do SimBrief: as mudanças feitas na rota anterior foram apagadas.", AMARELO)
        except Exception as ex:
            plano["erro"] = f"Não consegui baixar o plano do SimBrief: {ex}"
    return plano


def indice_proximo_fixo(prox_id):
    """Acha no plano o fixo que o GPS indica como próximo (procurando para a frente)."""
    dados = plano["dados"]
    if not dados or not prox_id:
        return None
    fixos = dados["fixos"]
    for i in range(plano["indice"], len(fixos)):
        if (fixos[i]["ident"] or "").upper() == prox_id.upper():
            plano["indice"] = i
            return i
    for i, f in enumerate(fixos):          # rota reiniciada / direto para
        if (f["ident"] or "").upper() == prox_id.upper():
            plano["indice"] = i
            return i
    return None


def distancia_pelo_plano(d):
    """Distância restante pela rota: até o próximo fixo + pernas seguintes."""
    i = indice_proximo_fixo(d.get("prox_id"))
    if i is None or d.get("prox_dist") is None:
        return None
    return d["prox_dist"] + plano["dados"]["fixos"][i]["restante_nm"]


# ---- Clima (METAR / TAF do aviationweather.gov) ----
clima_cache = {"ids": None, "momento": 0.0, "dados": None, "erro": None}


def baixar_estacoes(ids):
    """METAR e TAF (aviationweather.gov) de uma lista de códigos ICAO."""
    chave = ",".join(ids)
    estacoes = {i: {"icao": i, "metar": None, "taf": None, "categoria": None, "vento": None,
                    "temp": None, "qnh": None, "visib": None, "decod": None, "periodos": []}
                for i in ids}
    metars = json.loads(baixar_url(
        f"https://aviationweather.gov/api/data/metar?ids={chave}&format=json") or b"[]")
    for m in metars:
        est = estacoes.get((m.get("icaoId") or "").upper())
        if not est:
            continue
        est["metar"] = m.get("rawOb")
        est["categoria"] = m.get("fltCat")
        if m.get("wdir") is not None and m.get("wspd") is not None:
            rajada = f"G{m['wgst']}" if m.get("wgst") else ""
            est["vento"] = f"{m['wdir']}° {m['wspd']}{rajada} kt"
        est["temp"] = m.get("temp")
        est["qnh"] = m.get("altim")
        est["visib"] = m.get("visib")
        est["decod"] = efbd.decodificar_metar(m)
    tafs = json.loads(baixar_url(
        f"https://aviationweather.gov/api/data/taf?ids={chave}&format=json") or b"[]")
    for tf in tafs:
        est = estacoes.get((tf.get("icaoId") or "").upper())
        if est:
            est["taf"] = tf.get("rawTAF")
            est["periodos"] = efbd.decodificar_taf(tf)
    return estacoes


def obter_clima(ids):
    ids = [i for i in dict.fromkeys(i.upper() for i in ids if i) if len(i) == 4]
    if not ids:
        return {"erro": "Sem aeroportos para consultar (carregue o plano ou defina o destino).",
                "estacoes": []}
    chave = ",".join(ids)
    if clima_cache["ids"] == chave and time.time() - clima_cache["momento"] < 600:
        return clima_cache["dados"]
    erro, estacoes = None, {}
    try:
        estacoes = baixar_estacoes(ids)
    except Exception as ex:
        erro = f"Não consegui baixar METAR/TAF: {ex}"
        estacoes = {i: {"icao": i} for i in ids}
    dados = {"erro": erro, "estacoes": list(estacoes.values()),
             "atualizado": datetime.now().strftime("%H:%M")}
    clima_cache.update(ids=chave, momento=time.time(), dados=dados)
    return dados


clima_unico = {}


def clima_de(icao):
    """METAR/TAF de um aeroporto, com cache de 10 minutos."""
    icao = (icao or "").upper()
    if len(icao) != 4:
        return None
    guardado = clima_unico.get(icao)
    if guardado and time.time() - guardado[0] < 600:
        return guardado[1]
    try:
        est = baixar_estacoes([icao])[icao]
    except Exception:
        est = None
    clima_unico[icao] = (time.time(), est)
    return est


# ---- Base de aeroportos e diário de bordo ----
BASE = efbd.BaseAeroportos()
ESPACOS = decea.EspacosAereos()
AISWEB = decea.CartasAisweb()                   # Brasil
CARTAS = cartas_mundo.CartasMundo(AISWEB)       # Brasil e os outros países
DIARIO = efbd.Diario()


def info_aeroporto(codigo=None, perto=False):
    d = ULTIMO.get("d") or {}
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    if not BASE.pronta:
        return {"estado_base": BASE.estado, "erro": BASE.erro, "aeroporto": None}
    if perto:
        a, _ = BASE.mais_proximo(lat, lon, max_nm=200)
        codigo = a["icao"] if a else None
        if not codigo:
            return {"estado_base": BASE.estado, "erro": "Nenhum aeroporto a menos de 200 NM.",
                    "aeroporto": None}
    basico = BASE.buscar(codigo)
    if not basico:
        return {"estado_base": BASE.estado, "erro": f"Aeroporto {codigo} não encontrado.",
                "aeroporto": None}
    met = clima_de(basico["icao"])
    b = efb["brutos"]
    dist = (efbd.distancia_nm(lat, lon, basico["lat"], basico["lon"])
            if lat is not None else None)
    # vento: do simulador se o avião está perto; senão do METAR
    if dist is not None and dist <= 30 and isinstance(b.get("vento_vel"), (int, float)):
        vdir, vkt, fonte = b.get("vento_dir"), b.get("vento_vel"), "simulador (avião perto)"
    elif met and met.get("decod") and met["decod"].get("vento_kt") is not None:
        vdir, vkt, fonte = met["decod"].get("vento_dir"), met["decod"].get("vento_kt"), "METAR"
    else:
        vdir = vkt = fonte = None
    completo = BASE.buscar(codigo, vdir, vkt)
    return {"estado_base": BASE.estado, "erro": None, "aeroporto": completo, "metar": met,
            "vento": {"dir": vdir, "kt": vkt, "fonte": fonte}, "distancia_nm": dist}


# ---- Estado enviado ao tablet ----
_ANSI = re.compile(r"\x1b\[([0-9;]*)m")


def eventos_para_web(n=15):
    saida = []
    for ev in list(eventos)[-n:]:
        cor = "ok" if "\x1b[92m" in ev else "ruim" if "\x1b[91m" in ev else \
              "meio" if "\x1b[93m" in ev else ""
        limpo = _ANSI.sub("", ev).strip()
        hora, _, txt = limpo.partition("  ")
        saida.append({"hora": hora, "texto": txt.strip(), "cor": cor})
    return saida


def estado_para_web(endereco):
    d = ULTIMO.get("d") or {}
    e = ULTIMO.get("e") or {}
    pausado = bool(e.get("pausado"))
    motivo = motivo_da_taxa(d) if d else None
    if not d:
        situacao, tipo, falta = "aguardando o simulador", "meio", []
    elif TAXA_MANUAL["sim"]:
        situacao, tipo, falta = "TAXA MANUAL", "manual", []
    elif pausado:
        situacao, tipo, falta = "PAUSADO", "pausado", []
    elif motivo:
        situacao, tipo, falta = f"INSTÁVEL ({motivo})", "instavel", []
    elif esta_estavel(d):
        situacao, tipo, falta = "ESTÁVEL", "estavel", []
    else:
        situacao, tipo, falta = "INTERMEDIÁRIA", "meio", o_que_falta(d)
    lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
    wp_lat = wp_lon = None
    if lat is not None and d.get("brg") is not None and d.get("prox_dist") is not None:
        wp_lat, wp_lon = ponto_a_frente(lat, lon, d["brg"], d["prox_dist"])
    if d.get("prox_pelo_plano"):
        wp_lat, wp_lon = d["prox_lat"], d["prox_lon"]
    det = d.get("alvo_det")
    b = efb["brutos"]
    dados_plano = plano["dados"]
    dest_lat, dest_lon = DESTINO_LAT, DESTINO_LON
    if dest_lat is None and dados_plano:
        dest_lat, dest_lon = dados_plano.get("destino_lat"), dados_plano.get("destino_lon")
    indice = indice_proximo_fixo(d.get("prox_id")) if dados_plano else None
    gps = plano_do_gps(d, b, lat, lon, wp_lat, wp_lon)
    return {
        "endereco": endereco,
        "carto_chave": CARTO_CHAVE,
        "aviao": e.get("aviao"),
        "pausado": pausado,
        "ap_alarme": ALARME_AP["ativo"], "ap_desde": ALARME_AP["desde"],
        "ap_pausou": ALARME_AP["ativo"] and ALARME_AP["pausou"],
        "stall_alarme": ALARME_STALL["ativo"],
        "rota_alarme": ALARME_ROTA["ativo"], "rota_xtk": ALARME_ROTA["xtk"],
        "rota_lado": ALARME_ROTA["lado"], "rota_pausou": ALARME_ROTA["ativo"] and ALARME_ROTA["pausou"],
        "ap_ligado": d.get("ap_algum"), "ap_texto": texto_ap(d),
        "manual": TAXA_MANUAL["sim"],
        "atc": dict(ATC.estado, ligado=bool(ATC_AUTO)),
        "sessao": SESSAO["estado"], "sessao_msg": SESSAO["mensagem"],
        "plano_escolha": {"tipo": PLANO_ESCOLHA["tipo"], "versao": PLANO_ESCOLHA["versao"]},
        "taxa": d.get("taxa"), "limite": e.get("limite") or TAXA_ALTA, "perto_wp": e.get("perto_wp"),
        "situacao": situacao, "situacao_tipo": tipo, "falta": falta,
        "var_bank": d.get("var_bank"), "pico_bank": d.get("pico_bank"),
        "var_pitch": d.get("var_pitch"), "pico_pitch": d.get("pico_pitch"),
        "var_vs": d.get("var_vs"), "pico_vs": d.get("pico_vs"),
        "lim": {"bank_ok": VAR_BANK_OK, "bank_ruim": VAR_BANK_RUIM,
                "pitch_ok": VAR_PITCH_OK, "pitch_ruim": VAR_PITCH_RUIM,
                "vs_ok": VAR_VS_OK, "vs_ruim": VAR_VS_RUIM},
        "dist": d.get("dist_parada") if PONTO_PARADA["modo"] == "ponto" else d.get("dist_destino"),
        "fonte_dist": "ponto de parada" if PONTO_PARADA["modo"] == "ponto" else d.get("fonte_dist"),
        "dist_menu": (PONTO_PARADA_NM if PONTO_PARADA["modo"] == "ponto" else
                      DISTANCIA_RESERVA_NM if CHEGADA_POR_RAMPA else DISTANCIA_MENU_NM),
        "parada": (PONTO_PARADA["nome"] if PONTO_PARADA["modo"] == "ponto" else
                   f"{PONTO_PARADA['qtd']}º ponto ({PONTO_PARADA['fonte']})" if PONTO_PARADA["modo"] == "pontos"
                   else None),
        "parada_modo": PONTO_PARADA["modo"],
        "parada_qtd": PONTO_PARADA["qtd"] or None,
        "pontos_atingidos": e.get("pontos_max") if PONTO_PARADA["modo"] == "pontos" else pontos_atingidos(d),
        "pontos_total": len(fixos_da_rota()),
        "afastamento_rota": d.get("afastamento_rota"),
        "rota_longe_nm": PONTOS_ROTA_LONGE_NM,
        "destino": d.get("destino_id") or (dados_plano or {}).get("destino"),
        "hdg": d.get("hdg"), "alvo": det[3] if det else None, "crs": d.get("crs"),
        "fonte": d.get("fonte"), "proa": d.get("proa"), "trilha": d.get("trilha"),
        "wp_id": d.get("prox_id"), "wp_dist": d.get("prox_dist"),
        "wp_tempo": tempo_ate_wp(d) if d else None,
        "modo_hdg": ("parado (AP desligado)" if e.get("em_modo_hdg") is False and d.get("ap_algum") is False
                     else "parado (avião longe da rota do plano)"
                     if e.get("em_modo_hdg") and d.get("plano_longe") and d.get("crs") is None
                     else "sem rota no GPS do avião" if e.get("em_modo_hdg") and d.get("gps_vazio")
                     else "parado (AP fora do modo HDG)" if e.get("em_modo_hdg") is False
                     else "automático" if e.get("modo") == "auto" else "manual"),
        "alt": d.get("alt"), "vs": d.get("vs"), "gs": d.get("gs"),
        "lat": lat, "lon": lon, "wp_lat": wp_lat, "wp_lon": wp_lon,
        "dest_lat": dest_lat, "dest_lon": dest_lon,
        "plano_indice": indice,
        "gps": gps,
        "efb": {
            "vento": (f"{b['vento_dir']:.0f}° / {b['vento_vel']:.0f} kt"
                      if isinstance(b.get("vento_dir"), (int, float))
                      and isinstance(b.get("vento_vel"), (int, float)) else None),
            "vento_dir": b.get("vento_dir"), "vento_vel": b.get("vento_vel"),
            "temp": b.get("temp"), "visib_km": (b["visib"] / 1000
                                               if isinstance(b.get("visib"), (int, float)) else None),
            "pressao": b.get("pressao"),
            "precip": {2: "nenhuma", 4: "chuva", 8: "neve"}.get(int(b["precip"]))
                      if isinstance(b.get("precip"), (int, float)) else None,
            "comb_gal": b.get("comb_gal"), "comb_lb": b.get("comb_lb"),
            "peso_lb": b.get("peso_lb"), "ias": b.get("ias"), "tas": b.get("tas"),
            "alt_ind": b.get("alt_ind"),
            "hora_local": hora_txt(b.get("hora_local")), "hora_zulu": hora_txt(b.get("hora_zulu")),
            "com1": frequencia_mhz(efb["com1"]), "nav1": frequencia_mhz(efb["nav1"]),
            "combustivel": dados_combustivel(),
            "potencia": dados_potencia(),
            "voado_nm": (round(DIARIO.voo_atual["distancia_nm"], 1) if DIARIO.voo_atual else None),
            "voado_desde": (DIARIO.voo_atual or {}).get("origem"),
            "autobrake": valor_cabine("autobrake"), "spoiler_armado": valor_cabine("spoiler_armado"),
            "metar_aviao": efbd.metar_do_aviao(b, dia=b.get("dia_zulu")),
            "data_zulu": ([int(b["ano_zulu"]), int(b["mes_zulu"]), int(b["dia_zulu"])]
                          if all(isinstance(b.get(k), (int, float)) and b.get(k)
                                 for k in ("ano_zulu", "mes_zulu", "dia_zulu")) else None),
        },
        "tempo_sim": d.get("tempo_sim"),
        "chao": d.get("chao"),
        "altitude": dict(AJUSTE_VISTO, gatilhos=GATILHOS.para_web(),
                         std_auto=bool(STD_AUTO), std_altitude=STD_ALTITUDE_FT,
                         qnh_auto=bool(QNH_AUTO), qnh_altitude=QNH_ALTITUDE_FT),
        "alt_auto": dict(ALT_AUTO), "vertical": dict(VERTICAL),
        "plano_versao": (dados_plano or {}).get("versao"),
        "eventos": eventos_para_web(),
    }


def plano_do_gps(d, b, lat, lon, wp_lat, wp_lon):
    """O que o GPS do avião sabe da rota: fixo anterior, próximo e destino."""
    ant_lat, ant_lon = posicao_graus(b.get("gps_ant_lat"), b.get("gps_ant_lon"))
    prox_lat, prox_lon = posicao_graus(b.get("gps_prox_lat"), b.get("gps_prox_lon"))
    if d.get("prox_pelo_plano") or not (isinstance(prox_lat, (int, float)) and (prox_lat or prox_lon)):
        prox_lat, prox_lon = wp_lat, wp_lon                 # estimado por rumo e distância
    if not (isinstance(ant_lat, (int, float)) and (ant_lat or ant_lon)):
        ant_lat = ant_lon = None
    destino = d.get("destino_id")
    dest_lat = dest_lon = None
    if destino and BASE.pronta:
        ap = BASE.aeroportos.get(destino.upper())
        if ap:
            dest_lat, dest_lon = ap.get("lat"), ap.get("lon")
    alt = b.get("gps_prox_alt")
    total = b.get("gps_total")
    return {
        "ativo": bool(d.get("prox_id") or destino),
        "ant_id": texto(b.get("gps_ant_id")), "ant_lat": ant_lat, "ant_lon": ant_lon,
        "prox_id": d.get("prox_id"), "prox_lat": prox_lat, "prox_lon": prox_lon,
        "prox_dist": d.get("prox_dist"), "prox_tempo": tempo_ate_wp(d) if d else None,
        "prox_alt": alt * 3.28084 if isinstance(alt, (int, float)) and alt > 0 else None,
        "brg": d.get("brg"), "crs": d.get("crs"),
        "indice": int(b["gps_indice"]) if isinstance(b.get("gps_indice"), (int, float)) else None,
        "total": int(total) if isinstance(total, (int, float)) and total > 0 else None,
        "destino": destino, "dest_lat": dest_lat, "dest_lon": dest_lon,
        "dist_destino": d.get("dist_destino"), "ete": d.get("ete"),
    }


def endereco_local():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))       # não envia nada; só escolhe a interface
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def iniciar_servidor_web():
    """Sobe o servidor do tablet numa thread. Devolve o endereço ou None."""
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    from urllib.parse import urlparse, parse_qs
    endereco = f"http://{endereco_local()}:{PORTA_WEB}"

    class Tratador(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass                                    # não polui o terminal

        def responder(self, codigo, corpo, tipo="application/json; charset=utf-8"):
            if isinstance(corpo, (dict, list)):
                corpo = json.dumps(corpo, ensure_ascii=False, default=str).encode("utf-8")
            elif isinstance(corpo, str):
                corpo = corpo.encode("utf-8")
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def transmitir(self, endereco):
            """Canal aberto (Server-Sent Events): o programa manda o estado quando muda.
            Conectado: até 2 vezes por segundo. Desconectado: só quando algo acontece
            (mais um sinal de vida a cada 60 s, para descobrir telas que fecharam)."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            visto = -1
            try:
                while not PARAR.is_set():
                    if SESSAO["estado"] == "conectado":
                        time.sleep(0.5)                      # dados ao vivo do simulador
                    else:
                        with MUDANCA:
                            if CONTADOR["n"] == visto:
                                MUDANCA.wait(timeout=60)     # dorme até alguma mudança
                        if CONTADOR["n"] == visto and SESSAO["estado"] != "conectado":
                            self.wfile.write(b": vivo\n\n")  # comentário: a página ignora
                            self.wfile.flush()
                            continue
                    visto = CONTADOR["n"]
                    corpo = json.dumps(estado_para_web(endereco), ensure_ascii=False, default=str)
                    self.wfile.write(f"data: {corpo}\n\n".encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass                                         # a tela fechou

        def do_GET(self):
            url = urlparse(self.path)
            try:
                if url.path in ("/", "/index.html"):
                    with open(ARQUIVO_PAGINA, "rb") as f:
                        self.responder(200, f.read(), "text/html; charset=utf-8")
                elif url.path == "/api/estado":
                    self.responder(200, estado_para_web(endereco))
                elif url.path == "/api/eventos":
                    self.transmitir(endereco)
                elif url.path == "/api/plano":
                    forcar = "recarregar" in parse_qs(url.query)
                    pl = obter_plano(forcar)
                    self.responder(200, {"usuario": SIMBRIEF_USUARIO, "erro": pl["erro"],
                                         "plano": pl["dados"]})
                elif url.path == "/api/aeroporto":
                    garantir_bases()
                    q = parse_qs(url.query)
                    self.responder(200, info_aeroporto((q.get("icao") or [""])[0],
                                                       perto="perto" in q))
                elif url.path == "/api/navaids":
                    garantir_bases()
                    q = parse_qs(url.query)
                    try:
                        caixa = [float((q.get(k) or ["x"])[0]) for k in ("s", "w", "n", "e")]
                    except ValueError:
                        caixa = None
                    self.responder(200, {"estado_base": BASE.estado,
                                         "navaids": BASE.navaids_na_area(*caixa) if caixa else []})
                elif url.path == "/api/espacos":
                    garantir_bases()
                    q = parse_qs(url.query)
                    try:
                        caixa = [float((q.get(k) or ["x"])[0]) for k in ("s", "w", "n", "e")]
                    except ValueError:
                        caixa = None
                    self.responder(200, {"estado": ESPACOS.estado, "erro": ESPACOS.erro,
                                         "espacos": ESPACOS.na_area(*caixa) if caixa else []})
                elif url.path == "/api/cartas":
                    q = parse_qs(url.query)
                    AISWEB.chave, AISWEB.senha = AISWEB_CHAVE, AISWEB_SENHA
                    dp = plano["dados"] or {}
                    res = CARTAS.listar((q.get("icao") or [""])[0])
                    res = dict(res, origem=dp.get("origem"), destino=dp.get("destino"),
                               alternado=dp.get("alternado"), tem_chave=AISWEB.configurada(), paises=CARTAS.paises())
                    self.responder(200, res)
                elif url.path == "/api/carta":
                    q = parse_qs(url.query)
                    try:
                        self.responder(200, CARTAS.pdf((q.get("id") or [""])[0]), "application/pdf")
                    except Exception as ex:
                        self.responder(404, f"Não consegui abrir a carta: {ex}", "text/plain; charset=utf-8")
                elif url.path == "/api/aproximacoes":
                    self.responder(200, buscar_aproximacoes((parse_qs(url.query).get("icao") or [""])[0]))
                elif url.path == "/api/pln":
                    self.responder(200, obter_pln())
                elif url.path == "/api/painel":
                    self.responder(200, {"painel": ULTIMO.get("painel") if SESSAO["estado"] == "conectado" else None,
                                         "eventos": list(eventos)})
                elif url.path == "/api/voo":
                    self.responder(200, resumo_voo())
                elif url.path == "/api/plns":
                    self.responder(200, {"arquivos": listar_plns()})
                elif url.path == "/api/ajustes":
                    self.responder(200, ajustes_para_web())
                elif url.path == "/api/diario":
                    self.responder(200, DIARIO.listar())
                elif url.path == "/api/clima":
                    d = ULTIMO.get("d") or {}
                    dp = plano["dados"] or {}
                    ids = [dp.get("origem"), dp.get("destino"), dp.get("alternado"),
                           d.get("destino_id")]
                    self.responder(200, obter_clima(ids))
                else:
                    self.responder(404, {"erro": "não encontrado"})
            except FileNotFoundError:
                self.responder(500, "painel_tablet.html não encontrado ao lado do script.",
                               "text/plain; charset=utf-8")
            except Exception as ex:
                self.responder(500, {"erro": str(ex)})

        def do_POST(self):
            global SIMBRIEF_USUARIO, AISWEB_CHAVE, AISWEB_SENHA, CARTO_CHAVE, REDUZIR_POR_DESVIO, DESVIO_PAUSAR, ATC_AUTO, AP_PAUSAR
            try:
                tamanho = int(self.headers.get("Content-Length") or 0)
                corpo = json.loads(self.rfile.read(tamanho) or b"{}")
            except Exception:
                corpo = {}
            if self.path == "/api/conectar":
                ok, msg = pedir_conexao()
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/desconectar":
                ok, msg = pedir_desconexao()
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/encerrar":
                ok, msg = pedir_encerramento()
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/plano_escolha":
                ok, msg = aplicar_escolha_plano(corpo.get("tipo"), corpo.get("arquivo"), corpo.get("destino"))
                self.responder(200, {"ok": ok, "mensagem": msg, "voo": resumo_voo()})
            elif self.path == "/api/ajustes" and corpo.get("restaurar"):
                for nome, valor in PADROES.items():
                    definir(nome, valor)
                try:
                    salvar_ajustes()
                except Exception:
                    pass
                registrar("Ajustes voltaram ao padrão.", AMARELO)
                self.responder(200, {"ok": True, "mensagem": "Ajustes voltaram ao padrão"})
            elif self.path == "/api/testar_esc":
                def testar():
                    try:
                        ok, msg = apertar_esc_no_simulador()
                    except Exception as ex:
                        ok, msg = False, str(ex)
                    registrar(f"Teste do ESC: {msg}", VERDE if ok else AMARELO)
                threading.Thread(target=testar, daemon=True).start()
                self.responder(200, {"ok": True, "mensagem": "Testando o ESC no simulador…"})
            elif self.path == "/api/ajustes":
                aplicados, erros = ajustes_do_web(corpo.get("valores"))
                rotulos = {a[1]: f"{a[2]} ({a[4]:g} a {a[5]:g})" for a in AJUSTAVEIS}
                self.responder(200, {"ok": not erros, "aplicados": aplicados, "erros": erros,
                                     "mensagem": "Ajustes salvos" if not erros else
                                     "Fora do permitido, não salvei: "
                                     + "; ".join(rotulos.get(n, n) for n in erros)})
            elif self.path in ("/api/ponto_parada", "/api/parada"):
                if self.path == "/api/parada":
                    ok, msg = definir_parada(corpo.get("modo"), corpo.get("nome"), corpo.get("qtd"))
                else:
                    ok, msg = definir_ponto_parada(corpo.get("nome"))
                if ok:
                    registrar(msg, VERDE)
                avisar_mudanca()
                self.responder(200, {"ok": ok, "mensagem": msg, "voo": resumo_voo()})
            elif self.path == "/api/altitude":
                try:
                    ok, msg = pedir_altitude(corpo)
                except Exception as ex:
                    ok, msg = False, f"Não consegui: {ex}"
                if ok and ("ponto" in corpo or "apagar" in corpo):
                    registrar(msg, VERDE)
                avisar_mudanca()
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/rota":
                try:
                    res = mudar_rota(corpo)
                except Exception as ex:
                    res = {"ok": False, "mensagem": f"Não consegui: {ex}", "plano": plano["dados"]}
                avisar_mudanca()
                self.responder(200, res)
            elif self.path == "/api/vertical":
                ok, msg = mudar_vertical(corpo)
                avisar_mudanca()
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/opcoes":
                if "taxa_manual" in corpo and bool(corpo["taxa_manual"]) != TAXA_MANUAL["sim"]:
                    if SESSAO["estado"] == "conectado":
                        PEDIDOS["alternar_manual"] = True       # o laço registra e ajusta o estado
                    else:
                        TAXA_MANUAL["sim"] = bool(corpo["taxa_manual"])
                if "desacelerar_desvio" in corpo:
                    # um botão só: desliga a redução da taxa pelo desvio e a pausa do MSFS por desvio
                    # (o alarme sonoro de desvio continua, se estiver ligado)
                    REDUZIR_POR_DESVIO = DESVIO_PAUSAR = bool(corpo["desacelerar_desvio"])
                    registrar("Desaceleração por desvio de rota " +
                              ("LIGADA." if REDUZIR_POR_DESVIO else "DESLIGADA (o alarme continua)."),
                              VERDE if REDUZIR_POR_DESVIO else AMARELO)
                if "ap_pausar" in corpo:
                    AP_PAUSAR = bool(corpo["ap_pausar"])
                    registrar("Pausar o simulador se o piloto automático desligar: " +
                              ("LIGADO." if AP_PAUSAR else "DESLIGADO."),
                              VERDE if AP_PAUSAR else AMARELO)
                if "atc_auto" in corpo:
                    ATC_AUTO = bool(corpo["atc_auto"])
                    registrar("Resposta automática ao ATC " + ("LIGADA." if ATC_AUTO else "DESLIGADA."),
                              VERDE if ATC_AUTO else AMARELO)
                if "coleta" in corpo:
                    ligar_coleta() if corpo["coleta"] else desligar_coleta()
                try:
                    salvar_ajustes()
                except Exception:
                    pass
                avisar_mudanca()
                self.responder(200, {"ok": True, "voo": resumo_voo()})
            elif self.path == "/api/comando":
                acao = corpo.get("acao")
                mensagens = {"play_pause": ("alternar_pausa", "Play/Pause enviado"),
                             "ap_ciente": ("ap_ciente", "Alarme silenciado"),
                             "taxa_manual": ("alternar_manual", "Modo da taxa trocado"),
                             "despausar": ("despausar", "Despausar enviado"),
                             "hdg_auto": ("hdg_auto", "HDG automático enviado")}
                if acao in ("taxa_mais", "taxa_menos"):
                    if not TAXA_MANUAL["sim"]:
                        self.responder(200, {"ok": False, "mensagem":
                                             "Os botões + e − só funcionam na taxa manual"})
                    else:
                        PEDIDOS["taxa_passos"].append("mais" if acao == "taxa_mais" else "menos")
                        self.responder(200, {"ok": True, "mensagem":
                                             "Aumentando a taxa" if acao == "taxa_mais"
                                             else "Diminuindo a taxa"})
                elif acao == "atc_janela":
                    ATC.pedido_janela = True        # o vigia abre/fecha pela barra do simulador
                    self.responder(200, {"ok": True, "mensagem": "Enviado: " + ACOES_CABINE[acao][1]})
                elif acao in ACOES_CABINE:
                    PEDIDOS["acoes"].append(acao)
                    self.responder(200, {"ok": True, "mensagem": "Enviado: " + ACOES_CABINE[acao][1]})
                elif acao in mensagens:
                    chave, msg = mensagens[acao]
                    PEDIDOS[chave] = True
                    self.responder(200, {"ok": True, "mensagem": msg})
                else:
                    self.responder(400, {"ok": False, "mensagem": "comando desconhecido"})
            elif self.path == "/api/potencia_marca":
                ok, msg = marcar_potencia(corpo.get("nome"))
                if ok:
                    try:
                        salvar_ajustes()
                    except Exception:
                        pass
                self.responder(200, {"ok": ok, "mensagem": msg})
            elif self.path == "/api/carto":
                CARTO_CHAVE = (corpo.get("chave") or "").strip()
                try:
                    salvar_ajustes()
                except Exception:
                    pass
                self.responder(200, {"ok": True})
            elif self.path == "/api/aisweb":
                AISWEB_CHAVE = (corpo.get("chave") or "").strip()
                AISWEB_SENHA = (corpo.get("senha") or "").strip()
                AISWEB._listas.clear()
                try:
                    salvar_ajustes()
                except Exception:
                    pass
                self.responder(200, {"ok": True, "tem_chave": bool(AISWEB_CHAVE and AISWEB_SENHA)})
            elif self.path == "/api/simbrief":
                SIMBRIEF_USUARIO = (corpo.get("usuario") or "").strip()
                try:
                    salvar_ajustes()
                except Exception:
                    pass
                pl = obter_plano(forcar=True)
                self.responder(200, {"usuario": SIMBRIEF_USUARIO, "erro": pl["erro"],
                                     "plano": pl["dados"]})
            else:
                self.responder(404, {"erro": "não encontrado"})

    class Servidor(ThreadingHTTPServer):
        # no Windows, reaproveitar o endereço deixaria dois programas na mesma porta
        allow_reuse_address = os.name != "nt"

    try:
        servidor = Servidor(("0.0.0.0", PORTA_WEB), Tratador)
    except OSError as ex:
        print(f"Tablet: não consegui abrir a porta {PORTA_WEB} ({ex}).")
        return None
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    SERVIDOR_WEB["obj"] = servidor
    return endereco


SERVIDOR_WEB = {"obj": None}
PLANO_PLN = {"arquivo": None, "mtime": None, "dados": None, "erro": None}


def obter_pln():
    """Plano .PLN mais recente salvo pelo EFB (pasta planos, Documentos, Área de Trabalho, Downloads)."""
    pastas = efbd.pastas_de_planos(os.path.dirname(os.path.abspath(__file__)))
    escolhido = PLANO_ESCOLHA.get("arquivo") if PLANO_ESCOLHA["tipo"] == "pln" else None
    caminho = escolhido if escolhido and os.path.exists(escolhido) else efbd.pln_mais_recente(pastas)
    if not caminho:
        PLANO_PLN.update(arquivo=None, mtime=None, dados=None,
                         erro="Nenhum arquivo .PLN encontrado. Salve o plano no EFB do simulador "
                              "(ícone de disquete) na Área de Trabalho, em Documentos ou na pasta "
                              "planos do Fsbot.")
    elif caminho != PLANO_PLN["arquivo"] or os.path.getmtime(caminho) != PLANO_PLN["mtime"]:
        try:
            PLANO_PLN.update(arquivo=caminho, mtime=os.path.getmtime(caminho),
                             dados=efbd.ler_pln(caminho), erro=None)
        except Exception as ex:
            PLANO_PLN.update(arquivo=caminho, mtime=os.path.getmtime(caminho), dados=None,
                             erro=f"Não consegui ler {os.path.basename(caminho)}: {ex}")
    return {"arquivo": os.path.basename(PLANO_PLN["arquivo"]) if PLANO_PLN["arquivo"] else None,
            "salvo_em": PLANO_PLN["mtime"], "plano": PLANO_PLN["dados"], "erro": PLANO_PLN["erro"],
            "pastas": pastas}
DADOS_BAIXADOS = {"ok": False}


def ligar_coleta():
    """Liga o tablet: servidor web + leituras extras do simulador + bases de dados."""
    global USAR_WEB
    if SERVIDOR_WEB["obj"] is None:
        endereco = iniciar_servidor_web()
        if not endereco:
            registrar("Tablet: não consegui ligar (porta ocupada?).", VERMELHO)
            return False
        ULTIMO["endereco_web"] = endereco
        registrar(f"Tablet ligado: abra {endereco} no navegador (mesmo Wi-Fi).", VERDE)
    USAR_WEB = True
    return True


def garantir_bases():
    """Carrega a base de aeroportos e os espaços aéreos na primeira vez que forem
    necessários (ao conectar ou ao usar algo que precise deles), nunca ao abrir."""
    if DADOS_BAIXADOS["ok"]:
        return
    DADOS_BAIXADOS["ok"] = True
    BASE.carregar_em_segundo_plano()
    ESPACOS.carregar_em_segundo_plano()
    threading.Thread(target=CARTAS.limpar_antigas, daemon=True).start()


def desligar_coleta():
    """Desliga o tablet: para o servidor e as leituras extras (sobra só o acelerador)."""
    global USAR_WEB
    USAR_WEB = False
    if True:                     # a interface do PC usa o mesmo servidor: ele continua ligado
        registrar("Coleta de informações do tablet parada (leituras extras desligadas).", AMARELO)
        return
    servidor, SERVIDOR_WEB["obj"] = SERVIDOR_WEB["obj"], None
    ULTIMO["endereco_web"] = None
    if servidor is not None:
        threading.Thread(target=lambda: (servidor.shutdown(), servidor.server_close()),
                         daemon=True).start()
    registrar("Tablet desligado: coleta de informações parada.", AMARELO)


# ---------------- Programa principal ----------------
def main():
    SESSAO.update(estado="conectando", mensagem="Procurando o simulador…")
    try:
        sm = SimConnect()
    except Exception as ex:
        raise ConnectionError("Não encontrei o simulador. Abra o MSFS, entre no voo e tente de novo."
                              f" ({ex})")
    aq = AircraftRequests(sm, _time=50)
    ae = AircraftEvents(sm)

    hdg_inc = ae.find("HEADING_BUG_INC")
    hdg_dec = ae.find("HEADING_BUG_DEC")
    taxa_mais = ae.find("SIM_RATE_INCR")   # dobra a taxa (1→2→4→8→16)
    taxa_menos = ae.find("SIM_RATE_DECR")  # divide a taxa por 2
    pausar_sim = ae.find("PAUSE_ON")
    despausar_sim = ae.find("PAUSE_OFF")

    e = {
        # HDG
        "modo": "auto",
        "em_modo_hdg": True,     # False quando o AP não está no modo HDG
        "ultimo_enviado": None,
        "momento_envio": 0.0,
        "crs_quando_pausou": None,
        "alvo_tentado": None,
        # aceleração
        "estavel_desde": None,
        "momento_taxa": 0.0,
        "preparando_curva": False,
        "estabilizando": None,   # motivo da queda para 1x, até a leitura confirmar que chegou
        "sem_dados_desde": None,     # início da falha de leitura em andamento
        "sem_dados_avisado": False,
        "estavel_antes": False,      # o avião estava estável na última leitura completa?
        "perto_wp": False,
        "base_pendente": False,
        "suspeitas": 0,
        "manual_desde": 0.0,
        "hdg_manual": None,
        "limite": None,
        "deriva": None,
        # chegada
        "chegada_feita": False,
        # pausa
        "pausado": False,
        "pedido_pausa": False,   # setado pelo atalho global (outra thread)
        "pedido_esc": False,     # setado quando o jogador aperta ESC
        "atalho_ativo": False,
        # vigia do piloto automático
        "ap_visto_desde": None,
        "ap_armado": False,
    }
    leituras = 0
    cores = {"ok": VERDE, "meio": AMARELO, "ruim": VERMELHO}

    def avisar_ajuste(msg, cor):
        registrar(msg, cores[cor])
        print(f"{datetime.now():%H:%M:%S} {msg}", flush=True)
        if cor == "ruim":
            bipar()

    def avisar_vertical(msg, cor):
        VERTICAL["resultado"] = msg
        avisar_ajuste(msg, cor)

    def salvar_comando_vertical():
        try:
            salvar_ajustes()
        except Exception as ex:
            print(f"Não consegui salvar o comando de subida/descida: {ex}", flush=True)

    PEDIDOS["altitude"].clear()
    PEDIDOS["vertical_teste"] = PEDIDOS["vertical_agora"] = False
    VERTICAL["resultado"] = ""
    comandos = e["comandos"] = altitude_qnh.Comandos(sm, ae, avisar_ajuste)
    passagem_std, volta_qnh = altitude_qnh.PassagemSTD(), altitude_qnh.VoltaQNH()
    vertical = e["vertical"] = subida_descida.SubidaDescida(
        sm, ae, avisar_vertical, COMANDOS_VERTICAIS, salvar_comando_vertical)
    registrar("Conectado ao simulador.", VERDE)
    reconhecer_aviao(aq, sm, e)
    e["aviao_visto"] = time.time()
    garantir_bases()
    if PLANO_ESCOLHA["tipo"] == "simbrief" and not plano["dados"] and SIMBRIEF_USUARIO:
        threading.Thread(target=obter_plano, args=(True,), daemon=True).start()
    if PLANO_ESCOLHA["tipo"] == "destino" and DESTINO_LAT is None:
        threading.Thread(target=restaurar_escolha_plano, daemon=True).start()
    ULTIMO["e"] = e
    SESSAO.update(estado="conectado", desde=time.time(), aviao=e["aviao"],
                  mensagem=f"Conectado: {e['aviao'] or 'avião não identificado'}")
    if USAR_WEB:
        ligar_coleta()
    else:
        registrar("Tablet desligado (ligue pelo botão na janela).", AMARELO)

    def pedir_pausa():
        e["pedido_pausa"] = True

    if keyboard is not None and not USAR_TECLADO_GLOBAL:
        registrar("Teclado global desligado (USAR_TECLADO_GLOBAL = False): "
                  "use os botões da janela/tablet ou as teclas no terminal.", CINZA)
    elif keyboard is not None:
        try:
            keyboard.add_hotkey(ATALHO_GLOBAL, pedir_pausa)
            if ESC_DESCE_PARA_1X:
                # não bloqueia a tecla: o ESC continua abrindo o menu normalmente
                keyboard.on_press_key(
                    "esc", lambda _ev: (time.time() > ESC_PROPRIO_ATE["t"]
                                        and e.__setitem__("pedido_esc", True)))
            e["atalho_ativo"] = True
            registrar(f"Atalho global {ATALHO_GLOBAL.upper()} ativo.", CINZA)
        except Exception as ex:
            registrar(f"Atalho global indisponível ({ex}). Use P no terminal.", AMARELO)

    def alternar_pausa():
        e["pausado"] = not e["pausado"]
        e["estavel_desde"] = None
        e["preparando_curva"] = False
        if e["pausado"]:
            registrar("PAUSA: não mexo mais na taxa da simulação até você retomar.", AMARELO)
        else:
            registrar("RETOMADO: volta a acelerar quando estiver estável.", VERDE)

    def mudar_taxa(subir, motivo, cor=""):
        """Manda um degrau de taxa, respeitando a espera entre comandos."""
        if e["pausado"]:                    # em pausa o programa nunca mexe na taxa
            return False
        if time.time() - e["momento_taxa"] < ESPERA_APOS_TAXA:
            return False
        (taxa_mais if subir else taxa_menos)()
        e["momento_taxa"] = time.time()
        registrar(f"COMANDO {'SIM_RATE_INCR' if subir else 'SIM_RATE_DECR'}: {motivo}", cor)
        return True

    def voltar_hdg_auto(motivo):
        e["modo"] = "auto"
        e["ultimo_enviado"] = None
        e["alvo_tentado"] = None
        e["base_pendente"] = False
        e["suspeitas"] = 0
        registrar(f"HDG automático de novo ({motivo}).", VERDE)

    def vigiar_ap(d, e):
        """Alarme e pausa do simulador quando o piloto automático desliga em voo
        (só depois de vê-lo ligado 3 s; uma vez por desligamento)."""
        if not (VERIFICAR_AP or AP_PAUSAR):
            e["ap_armado"], e["ap_visto_desde"] = False, None
            return
        agora = time.time()
        ligado = ler_ap_ja(aq)
        if ligado is None:
            ligado = d.get("ap_algum")
        d["ap_algum"] = ligado
        if d.get("chao") or ligado is None:
            e["ap_armado"], e["ap_visto_desde"] = False, None
            return
        if ligado:
            e["ap_visto_desde"] = e["ap_visto_desde"] or agora
            if agora - e["ap_visto_desde"] >= 3:
                e["ap_armado"] = True
            e["ap_ligado_em"] = agora
            if ALARME_AP["ativo"]:
                ALARME_AP["ativo"] = False
                registrar("Piloto automático LIGADO de novo.", VERDE)
            return
        e["ap_visto_desde"] = None
        if not e["ap_armado"]:
            return
        while time.time() - agora < AP_CONFIRMA_S:          # ignora piscadas, sem esperar outro ciclo
            time.sleep(0.05)
            if ler_ap_ja(aq) is not False:
                return
        e["ap_armado"] = False                              # um alarme por desligamento
        dist = d.get("dist_destino")
        if isinstance(dist, (int, float)) and dist < AP_SILENCIO_PERTO_NM:
            registrar(f"Piloto automático desligado a {dist:.0f} NM do destino (sem alarme nem pausa).", CINZA)
            return
        # a pausa vem antes de tudo: cada comando de taxa leva 0,3 s com o avião sem piloto automático
        altura = ler(aq, "PLANE_ALT_ABOVE_GROUND") if AP_PAUSAR else None
        baixo = isinstance(altura, (int, float)) and altura < AP_PAUSAR_ALTURA_FT
        pausou, erro = False, None
        if AP_PAUSAR and not baixo:
            try:
                pausar_sim()
                pausou = True
            except Exception as ex:
                erro = ex
        demora = time.time() - e.get("ap_ligado_em", agora)
        ALARME_AP.update(ativo=bool(VERIFICAR_AP), desde=agora, pausou=pausou)
        registrar("ATENÇÃO: PILOTO AUTOMÁTICO DESLIGOU!", VERMELHO)
        print(f"{datetime.now():%H:%M:%S} AP desligou: {detalhe_instabilidade(d)} | {d.get('balanco')}", flush=True)
        if VERIFICAR_AP:
            bipar()
        if pausou:
            registrar("COMANDO PAUSE_ON: simulador PAUSADO porque o piloto automático desligou. "
                      "Para continuar: tecla Pause ou botão Despausar.", VERMELHO)
            print(f"{datetime.now():%H:%M:%S} AP desligou: pausa enviada {demora:.1f} s depois da última "
                  f"leitura com ele ligado (ciclo {e.get('ciclo', 0):.2f} s, taxa {d.get('taxa')})", flush=True)
        elif baixo:
            registrar(f"A {altura:.0f} pés do solo: não pausei o simulador.", AMARELO)
        elif erro is not None:
            registrar(f"Não consegui pausar o simulador ({erro}).", AMARELO)
        if not TAXA_MANUAL["sim"]:
            mexer = not e["pausado"]                        # em pausa da aceleração a taxa é do jogador
            ir_para_1x(ler(aq, "SIMULATION_RATE"), "piloto automático desligou")
            if pausou and mexer:
                # se o simulador ignorar a taxa enquanto está pausado, desce assim que despausar
                e["conferir_1x"] = {"relogio": ler(aq, "ABSOLUTE_TIME") or 0, "andando": None, "vezes": 0}

    def conferir_1x(d, e):
        """Depois da pausa por AP desligado: ao despausar, garante que a taxa ficou em 1x."""
        c = e.get("conferir_1x")
        if not c:
            return
        if not e["pausado"] or TAXA_MANUAL["sim"] or c["vezes"] >= 3:   # o jogador retomou o controle
            e["conferir_1x"] = None
            return
        agora, relogio = time.time(), d.get("tempo_sim")
        if relogio is None or relogio <= c["relogio"]:
            c["andando"] = None                             # ainda pausado
            return
        c["relogio"] = relogio
        c["andando"] = c["andando"] or agora
        if agora - c["andando"] < 0.5:                      # comandos que estavam na fila já valeram
            return
        taxa = ler(aq, "SIMULATION_RATE")
        if isinstance(taxa, (int, float)) and taxa > 1:
            n = round(math.log2(taxa))
            for _ in range(n):
                taxa_menos()
                time.sleep(0.1)
            registrar(f"COMANDO SIM_RATE_DECR x{n}: 1x (ao despausar).", AMARELO)
            c.update(andando=agora, vezes=c["vezes"] + 1)
        elif taxa is not None:
            e["conferir_1x"] = None

    def iniciar_manobra(alt, motivo):
        """A altitude nova foi confirmada no avião: com a chave ligada, começa a subir ou descer."""
        if VERTICAL["ligado"]:
            vertical.pedir(alt, motivo)

    def iniciar_ao_ligar(d, e):
        """Chave ligada no meio do voo: o seletor pode já ter recebido a altitude deste ponto, e ela
        só seria mandada de novo na próxima troca. Começa agora, se o seletor ainda está nela."""
        if e.get("alt_ponto_novo") or "alt" in comandos.pendentes:
            return                              # há uma troca a caminho: espera ela terminar
        PEDIDOS["vertical_agora"] = False
        if not VERTICAL["ligado"] or d.get("chao") is not False or not e.get("alt_ponto") or vertical.pedido:
            return
        alvo = e["alt_ponto"][1]
        comandos.ler_altitude()
        if comandos.alt is None or abs(comandos.alt - alvo) > 50:
            lido = "não foi lido" if comandos.alt is None else f"está em {comandos.alt:.0f} pés"
            avisar_vertical(f"O seletor {lido}, não nos {alvo} pés do ponto atual: não iniciei nada. "
                            "Vale a partir da próxima troca.", "meio")
        else:
            vertical.pedir(alvo, "ponto atual")

    def reduzir_para_manobra(d, e):
        """Como na curva: desce direto para TAXA_MANOBRA ANTES de trocar o modo vertical."""
        taxa = t = d.get("taxa") or 1
        if taxa <= TAXA_MANOBRA or e["pausado"] or TAXA_MANUAL["sim"]:
            return
        n = 0
        while t > TAXA_MANOBRA:
            taxa_menos()
            t /= 2
            n += 1
            time.sleep(0.15)
        e["momento_taxa"], e["estavel_desde"] = time.time(), None
        d["taxa"] = t
        registrar(f"COMANDO SIM_RATE_DECR x{n}: {taxa:g}x -> {t:g}x (antes da subida/descida)", AMARELO)
        time.sleep(0.3)

    def ajustar_altitude_no_ponto(d, e):
        """Ajuste ponto a ponto: quando o próximo ponto (ou a altitude dele) muda, gira o seletor.
        Só manda na mudança: se o jogador girar o botão, vale o dele até o ponto seguinte."""
        if not ALT_AUTO["ligado"]:
            e["alt_ponto"] = e["alt_ponto_novo"] = None
            return
        alt, f, situacao = altitude_do_proximo(d)
        ALT_AUTO.update(alt=alt, ponto=f and f.get("ident"), situacao=situacao)
        if alt is None:
            e["alt_ponto_novo"] = None
            return
        novo = (f["uid"], alt)
        if novo == e.get("alt_ponto"):
            e["alt_ponto_novo"] = None
            return
        visto = e.get("alt_ponto_novo")
        if not visto or visto[0] != novo:               # espera firmar: a perna pode oscilar no ponto
            e["alt_ponto_novo"] = (novo, time.time())
        elif time.time() - visto[1] >= ALT_AUTO_FIRME_S:
            mesma_alt = e.get("alt_ponto") and e["alt_ponto"][1] == alt
            e["alt_ponto"], e["alt_ponto_novo"] = novo, None
            if not mesma_alt:                           # cruzeiro: não repete o comando em cada ponto
                comandos.pedir(alt, None, f"para {f.get('ident')}", depois_alt=iniciar_manobra)

    def trocar_altimetro(d):
        """STD na subida e QNH do destino na descida."""
        if not STD_AUTO and not QNH_AUTO:
            return
        alt, vs = comandos.ler_indicada(), d.get("vs")
        descendo = vs is not None and vs < altitude_qnh.DESCIDA_FPM
        if passagem_std.passou(alt, STD_ALTITUDE_FT if STD_AUTO else None, descendo):
            comandos.pedir_std(f"passou de {STD_ALTITUDE_FT:g} pés")
            volta_qnh.armar()
        icao = destino_do_voo(d)
        if QNH_AUTO and descendo and alt is not None and alt < QNH_ALTITUDE_FT + 8000:
            preparar_qnh_destino(icao)
        if not volta_qnh.passou(alt, d.get("alt"), vs, QNH_ALTITUDE_FT if QNH_AUTO else None):
            return
        motivo = f"descendo por {QNH_ALTITUDE_FT:g} pés"
        if not comandos.em_std():
            registrar(f"Altímetro já fora do STD: não mexi no QNH ({motivo}).", CINZA)
            return
        metar = QNH_DESTINO["qnh"] if icao and QNH_DESTINO["icao"] == icao else None
        qnh, fonte = altitude_qnh.escolher_qnh(metar, ler(aq, "SEA_LEVEL_PRESSURE"))
        print(f"QNH na descida: destino={icao} METAR={metar} escolhido={qnh} ({fonte})", flush=True)
        if qnh is None:
            avisar_ajuste(f"ATENÇÃO: sem QNH do destino ({motivo}). O altímetro continua em STD: "
                          "ajuste à mão.", "ruim")
        else:
            comandos.pedir(None, round(qnh, 2), motivo + (f", METAR de {icao}" if fonte == "METAR" else
                                                          ", pressão do simulador onde o avião está"))

    def vigiar_altitude(d, e):
        """Trocas de altitude e QNH: pedidos da tela e gatilhos por ponto."""
        while PEDIDOS["altitude"]:
            alt, qnh = PEDIDOS["altitude"].pop(0)
            if alt is not None:
                vertical.cancelar()             # o jogador assumiu a altitude
            comandos.pedir(alt, qnh, "pedido seu")
        if d.get("chao") is False:
            e["gat_no_ar"], e["gat_chao_desde"] = True, None
            lat, lon = posicao_graus(d.get("lat"), d.get("lon"))
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                disparados, longe = GATILHOS.verificar(
                    lambda g: distancia_nm(lat, lon, g["lat"], g["lon"]),
                    lambda g: passou_pela_rota(d, g))
                for g in disparados:
                    comandos.pedir(g["alt"], g["qnh"], f"passou por {g['nome']}", iniciar_manobra)
                for g in longe:
                    avisar_ajuste(f"ATENÇÃO: passou a {g['menor']:.0f} NM de {g['nome']}, longe demais: "
                                  f"não mudei {altitude_qnh.descrever(g['alt'], g['qnh'])}.", "ruim")
        elif d.get("chao") and e.get("gat_no_ar"):
            # pousou (10 s no chão, para ignorar um quique): gatilho esquecido não vale no voo seguinte
            e["gat_chao_desde"] = e.get("gat_chao_desde") or time.time()
            if time.time() - e["gat_chao_desde"] > 10:
                e["gat_no_ar"] = False
                if ALT_AUTO["ligado"]:
                    registrar("Pouso: " + ligar_altitude_automatica(False), AMARELO)
                if VERTICAL["ligado"]:
                    registrar("Pouso: " + mudar_vertical({"ligado": False})[1], AMARELO)
                n = GATILHOS.limpar()
                if n:
                    registrar(f"Pouso: {n} gatilho(s) de altitude/QNH que sobraram foram apagados.", AMARELO)
        ajustar_altitude_no_ponto(d, e)
        if d.get("chao") is False:
            e["std_vez"] = (e.get("std_vez") or 0) + 1
            if e["std_vez"] % 3 == 0:
                trocar_altimetro(d)
        elif d.get("chao"):
            passagem_std.rearmar()
            volta_qnh.desarmar()
        comandos.ciclo()
        if PEDIDOS["vertical_teste"]:
            PEDIDOS["vertical_teste"] = False
            comandos.ler_altitude()
            if comandos.alt is None:
                avisar_vertical("Teste: não consegui ler a altitude selecionada.", "ruim")
            else:
                vertical.pedir(round(comandos.alt), "teste", teste=True)
        if PEDIDOS["vertical_agora"]:
            iniciar_ao_ligar(d, e)
        vertical.ciclo(d, lambda: ler(aq, "PLANE_ALT_ABOVE_GROUND"), SUBIR_DESCER_ALTURA_FT,
                       lambda: reduzir_para_manobra(d, e))
        VERTICAL.update(vertical.para_web())
        AJUSTE_VISTO.update(alt=comandos.alt, qnh=comandos.qnh, std=comandos.std)

    def vigiar_stall(d, e):
        """Aviso de stall do simulador: alarme na hora e 1x; some 3 s depois do aviso acabar."""
        if not VERIFICAR_STALL:
            return
        agora = time.time()
        if d.get("stall") and not d.get("chao"):
            ALARME_STALL["ultimo"] = agora
            if not ALARME_STALL["ativo"]:
                ALARME_STALL.update(ativo=True, desde=agora)
                registrar("ATENÇÃO: AVISO DE STALL!", VERMELHO)
                bipar()
                if not TAXA_MANUAL["sim"]:
                    ir_para_1x(ler(aq, "SIMULATION_RATE"), "aviso de stall")
        elif ALARME_STALL["ativo"] and agora - (ALARME_STALL["ultimo"] or 0) > 3:
            ALARME_STALL["ativo"] = False
            registrar("Aviso de stall terminou. Aperte Play para voltar a acelerar.", AMARELO)

    def vigiar_rota(d, e):
        """Alarme quando o avião fica mais de DESVIO_ALARME_NM fora da rota por DESVIO_ALARME_S."""
        xtk = desvio_lateral(d)
        if xtk is not None and d.get("folga_curva"):     # cortar a curva por dentro não é sair da rota
            xtk = math.copysign(max(0.0, abs(xtk) - d["folga_curva"]), xtk)
        if e.get("saindo_curva") and not d.get("prox_pelo_plano"):
            xtk = None      # o GPS troca de perna antes do ponto: a distância até a nova não é desvio
        ALARME_ROTA["xtk"] = xtk
        if not VERIFICAR_ROTA or d.get("chao") or xtk is None or e.get("modo") != "auto":
            e["rota_fora_desde"] = None
            if ALARME_ROTA["ativo"] and (xtk is None or d.get("chao")):
                ALARME_ROTA["ativo"] = False
            return
        agora = time.time()
        if abs(xtk) < DESVIO_ALARME_NM * 0.5:            # voltou para perto da rota
            e["rota_fora_desde"] = None
            ALARME_ROTA["silenciado"] = False
            if ALARME_ROTA["ativo"]:
                ALARME_ROTA["ativo"] = False
                registrar(f"De volta à rota ({abs(xtk):.1f} NM).", VERDE)
            return
        if abs(xtk) < DESVIO_ALARME_NM:
            e["rota_fora_desde"] = None
            return
        e["rota_fora_desde"] = e.get("rota_fora_desde") or agora
        lado = "direita" if xtk > 0 else "esquerda"
        ALARME_ROTA["lado"] = lado
        if (not ALARME_ROTA["ativo"] and not ALARME_ROTA["silenciado"]
                and agora - e["rota_fora_desde"] >= DESVIO_ALARME_S):
            ALARME_ROTA.update(ativo=True, desde=agora, pausou=False)
            registrar(f"ATENÇÃO: {abs(xtk):.1f} NM à {lado} da rota!", VERMELHO)
            print(f"{datetime.now():%H:%M:%S} DESVIO {xtk:.2f} NM lat={d.get('lat')} lon={d.get('lon')} "
                  f"wp={d.get('prox_id')} dist={d.get('prox_dist')} brg={d.get('brg')} "
                  f"crs={d.get('crs')} fonte={d.get('fonte')}", flush=True)
            bipar()
        if (DESVIO_PAUSAR and ALARME_ROTA["ativo"] and not ALARME_ROTA["pausou"]
                and agora - ALARME_ROTA["desde"] >= DESVIO_PAUSA_S):
            ALARME_ROTA["pausou"] = True
            if not TAXA_MANUAL["sim"]:
                ir_para_1x(ler(aq, "SIMULATION_RATE"), "desvio da rota")
            try:
                pausar_sim()
                registrar(f"COMANDO PAUSE_ON: simulador PAUSADO — {abs(xtk):.1f} NM fora da rota "
                          f"há mais de {DESVIO_PAUSA_S:.0f} s. Corrija e despause (tecla Pause, "
                          "botão Despausar ou tablet).", VERMELHO)
            except Exception as ex:
                registrar(f"Não consegui pausar o simulador ({ex}).", AMARELO)
            bipar()

    def ir_para_1x(taxa_atual, motivo):
        """Desce direto para 1x (vários comandos seguidos) e para de acelerar.
        Em pausa não faz nada: a taxa fica como o jogador deixou."""
        if e["pausado"]:
            registrar(f"{motivo.capitalize()} (em pausa: não mexo na taxa).", AMARELO)
            return
        taxa = taxa_atual or 1
        enviados = 0
        while taxa > 1:
            taxa_menos()
            taxa /= 2
            enviados += 1
            time.sleep(0.3)
        if enviados:
            registrar(f"COMANDO SIM_RATE_DECR x{enviados}: 1x ({motivo}).", AMARELO)
        e["momento_taxa"] = time.time()
        if not e["pausado"]:
            e["pausado"] = True
            e["estavel_desde"] = None
            e["preparando_curva"] = False
            registrar("Aceleração parada. Aperte P para retomar.", AMARELO)

    try:
        while not PARAR.is_set() and not DESCONECTAR.is_set():
            # ---- teclas ----
            if msvcrt is not None:
                while msvcrt.kbhit():
                    tecla = msvcrt.getwch()
                    if tecla.lower() == "p":
                        alternar_pausa()
                    elif tecla.lower() == "d":
                        PEDIDOS["despausar"] = True
                    elif tecla.lower() == "h":
                        PEDIDOS["hdg_auto"] = True
                    elif tecla.lower() == "m":
                        PEDIDOS["alternar_manual"] = True
                    elif (tecla == "\x1b" and ESC_DESCE_PARA_1X
                          and time.time() > ESC_PROPRIO_ATE["t"]):
                        e["pedido_esc"] = True
            if e["pedido_pausa"]:
                e["pedido_pausa"] = False
                alternar_pausa()
            if PEDIDOS["alternar_pausa"]:          # botão Play/Pause da janela
                PEDIDOS["alternar_pausa"] = False
                if TAXA_MANUAL["sim"]:
                    registrar("Taxa em modo MANUAL: o Play/Pause não age. "
                              "Volte ao automático (botão TAXA ou tecla M).", AMARELO)
                else:
                    alternar_pausa()
            while PEDIDOS["taxa_passos"]:          # botões + e − (só na taxa manual)
                passo = PEDIDOS["taxa_passos"].pop(0)
                if not TAXA_MANUAL["sim"]:
                    continue
                (taxa_mais if passo == "mais" else taxa_menos)()
                e["momento_taxa"] = time.time()
                registrar(f"COMANDO {'SIM_RATE_INCR' if passo == 'mais' else 'SIM_RATE_DECR'}: "
                          f"botão {'+' if passo == 'mais' else '−'} (taxa manual)", CINZA)
                time.sleep(0.15)
            if PEDIDOS["alternar_manual"]:         # botão TAXA (janela/tablet) ou tecla M
                PEDIDOS["alternar_manual"] = False
                TAXA_MANUAL["sim"] = not TAXA_MANUAL["sim"]
                e["estavel_desde"] = None
                e["preparando_curva"] = False
                if TAXA_MANUAL["sim"]:
                    registrar("TAXA MANUAL: o script não acelera nem desacelera mais. "
                              "Você controla a taxa no simulador.", AMARELO)
                else:
                    registrar("TAXA AUTOMÁTICA: o script volta a controlar a aceleração.", VERDE)
                try:
                    salvar_ajustes()
                except Exception:
                    pass

            if PEDIDOS.pop("ap_ciente", False):
                if ALARME_AP["ativo"]:
                    ALARME_AP["ativo"] = False
                    registrar("Alarme do piloto automático silenciado.", CINZA)
                if ALARME_STALL["ativo"]:
                    ALARME_STALL["ativo"] = False
                if ALARME_ROTA["ativo"]:
                    ALARME_ROTA.update(ativo=False, silenciado=True)   # volta a valer depois de retornar à rota
                    registrar("Alarme de desvio silenciado até voltar à rota.", CINZA)
            while PEDIDOS["acoes"]:                # autobrake / spoilers pedidos pelo tablet
                acao = PEDIDOS["acoes"].pop(0)
                evento, texto_acao = ACOES_CABINE[acao]
                try:
                    ae.find(evento)()
                    registrar(f"COMANDO {evento}: {texto_acao}.", VERDE)
                except Exception as ex:
                    registrar(f"{evento} não funcionou neste avião ({ex}).", AMARELO)
                if not acao.startswith("atc"):
                    time.sleep(0.15)
                    efb["brutos"]["autobrake"] = ler(aq, "AUTO_BRAKE_SWITCH_CB")  # mostra já o efeito
                    efb["brutos"]["spoiler_armado"] = ler(aq, "SPOILERS_ARMED")

            if PEDIDOS["despausar"]:
                PEDIDOS["despausar"] = False
                despausar_sim()
                ALARME_AP["pausou"] = False
                registrar("COMANDO PAUSE_OFF: simulador despausado "
                          "(aceleração continua parada; P para retomar).", VERDE)

            if e["pedido_esc"]:
                e["pedido_esc"] = False
                if TAXA_MANUAL["sim"]:
                    registrar("ESC apertado (taxa manual: não mexo na taxa).", AMARELO)
                else:
                    registrar("ESC apertado.", AMARELO)
                    ir_para_1x(ler(aq, "SIMULATION_RATE"), "menu aberto")

            if time.time() - e["aviao_visto"] > 10:
                e["aviao_visto"] = time.time()
                reconhecer_aviao(aq, sm, e)
            inicio_leitura = time.time()
            d = escolher_distancia(completar_vs(ler_tudo(aq)))
            e["ciclo"] = time.time() - inicio_leitura
            leituras += 1
            aviso_leitura = tolerar_falha(d, e, time.time())
            if aviso_leitura:
                registrar(aviso_leitura, VERDE if e["sem_dados_desde"] is None else VERMELHO)
                print(f"{datetime.now():%H:%M:%S} {aviso_leitura}", flush=True)
            ULTIMO["d"] = d
            if time.time() - e.get("pln_visto", 0) > 20:     # plano salvo pelo EFB (destino/distância)
                e["pln_visto"] = time.time()
                try:
                    obter_pln()
                except Exception:
                    pass
            anotar_ap(d, e)
            fonte_rota = ("longe" if d.get("plano_longe") else d.get("fonte") if d.get("prox_pelo_plano")
                          else "GPS")
            if fonte_rota != e.get("fonte_rota"):
                e["fonte_rota"] = fonte_rota
                registrar(f"Avião a {d['plano_longe']:.0f} NM da rota do plano: usando o GPS." if fonte_rota == "longe"
                          else f"Seguindo a rota: {fonte_rota}.", AMARELO if fonte_rota == "longe" else CINZA)
            vigiar_ap(d, e)
            conferir_1x(d, e)
            vigiar_altitude(d, e)
            perto = perto_do_waypoint(d, e)
            vigiar_rota(d, e)
            vigiar_stall(d, e)
            lat_g, lon_g = posicao_graus(d.get("lat"), d.get("lon"))
            evento_diario = DIARIO.atualizar(d.get("chao"), d.get("gs"), lat_g, lon_g,
                                             d.get("tempo_sim"), e.get("aviao"),
                                             efb["brutos"].get("comb_gal"), BASE)
            if evento_diario:
                registrar(evento_diario, VERDE)
            if _unidade["graus"] and not e.get("unidade_avisada"):
                e["unidade_avisada"] = True
                registrar(f"Ângulos chegando em GRAUS (valor {_unidade['detectado_em']:.1f}): "
                          f"conversão ajustada.", AMARELO)
            agora = time.time()

            # ================= 0) Chegada: sinal de rampa ou distância =================
            dist = d["dist_destino"]
            motivo_chegada = None
            if e.get("parada_versao") != PONTO_PARADA["versao"]:   # ponto novo: vale de novo
                e["parada_versao"] = PONTO_PARADA["versao"]
                e["chegada_feita"] = False
                e["parada_menor"] = None
                e["pontos_max"] = None
            dp = d.get("dist_parada")
            if PONTO_PARADA["modo"] == "pontos":
                n = pontos_atingidos(d)
                if n is not None:
                    e["pontos_max"] = max(e.get("pontos_max") or 0, n)   # não volta atrás
            if not e["chegada_feita"] and not d["chao"] and PONTO_PARADA["modo"] == "pontos":
                if (e.get("pontos_max") or 0) >= PONTO_PARADA["qtd"]:
                    motivo_chegada = f"{PONTO_PARADA['qtd']} pontos da rota atingidos"
            elif not e["chegada_feita"] and not d["chao"] and PONTO_PARADA["modo"] == "ponto":
                # ponto escolhido: para perto dele, ou se passou por ele (a distância voltou a crescer)
                if dp is not None:
                    menor = e.get("parada_menor")
                    e["parada_menor"] = dp if menor is None else min(menor, dp)
                    if dp <= PONTO_PARADA_NM:
                        motivo_chegada = f"{dp:.1f} NM de {PONTO_PARADA['nome']}"
                    elif menor is not None and menor < 5 and dp > menor + 0.5:
                        motivo_chegada = f"passou por {PONTO_PARADA['nome']}"
            elif not e["chegada_feita"] and not d["chao"]:
                if CHEGADA_POR_RAMPA:
                    # rampa: precisa estar perto do destino (evita o ILS da decolagem).
                    # Sem distância conhecida, só vale a rampa capturada pelo AP.
                    perto_destino = dist is not None and dist <= RAMPA_DIST_MAX_NM
                    if d.get("rampa") and (perto_destino or d.get("rampa_capturada")):
                        e["rampa_desde"] = e.get("rampa_desde") or agora
                    else:
                        e["rampa_desde"] = None
                    if e["rampa_desde"] and agora - e["rampa_desde"] >= 3:   # 3 s firme: evita um pulo do sinal
                        motivo_chegada = "sinal de rampa (vertical path)"
                    elif dist is not None and dist <= DISTANCIA_RESERVA_NM:
                        motivo_chegada = f"{DISTANCIA_RESERVA_NM} NM do destino, sem sinal de rampa"
                elif dist is not None and dist <= DISTANCIA_MENU_NM:
                    motivo_chegada = f"{DISTANCIA_MENU_NM} NM do destino"
            if motivo_chegada:
                e["chegada_feita"] = True
                e["chegada_motivo"] = motivo_chegada
                faltam = f" Faltam {dist:.1f} NM para o destino." if dist is not None else ""
                registrar(f"Chegada: {motivo_chegada}.{faltam}", AMARELO)
                # 1) desce para 1x e para de acelerar
                if not e["pausado"]:
                    ir_para_1x(d["taxa"], motivo_chegada)
                    d["taxa"] = 1
                # 3) abre o menu (ESC) ou pausa
                feito = False
                if ACAO_CHEGADA == "menu":
                    try:
                        feito, msg = apertar_esc_no_simulador()
                        registrar(f"COMANDO ESC: {msg}.", VERDE if feito else AMARELO)
                    except Exception as ex:
                        registrar(f"Não consegui apertar ESC ({ex}).", AMARELO)
                    time.sleep(0.2)
                    e["pedido_esc"] = False  # o ESC foi nosso, não do jogador
                if not feito:
                    pausar_sim()
                    registrar("COMANDO PAUSE_ON: simulador pausado.", VERDE)

            # ================= 1) HDG = CRS =================
            # no chão (táxi, depois do pouso) não mexe no knob de HDG
            # fora do modo HDG (ex.: NAV/LNAV/GPS) o programa não mexe no knob de HDG
            em_hdg = d.get("modo_hdg_ap") is True or not SO_EM_MODO_HDG
            if em_hdg != e["em_modo_hdg"]:
                e["em_modo_hdg"] = em_hdg
                if em_hdg:
                    # o knob pode ter mudado enquanto estava em outro modo: recomeça do zero
                    e["ultimo_enviado"] = None
                    e["alvo_tentado"] = None
                    e["base_pendente"] = False
                    e["suspeitas"] = 0
                    registrar("Piloto automático no modo HDG: volto a ajustar o HDG.", VERDE)
                else:
                    registrar("Piloto automático fora do modo HDG: não mexo no HDG.", AMARELO)
            if (em_hdg and d["crs"] is not None and d["hdg"] is not None
                    and not d["chao"]):
                crs, hdg = d["crs"], d["hdg"]
                alvo = e["alvo_hdg"] = calcular_hdg_alvo(d, e)
                assentou = agora - e["momento_envio"] > ESPERA_APOS_ENVIO

                if PEDIDOS["hdg_auto"]:
                    PEDIDOS["hdg_auto"] = False
                    if e["modo"] != "auto":
                        voltar_hdg_auto("pedido seu")

                if e["modo"] == "auto":
                    if assentou and e["base_pendente"]:
                        # o knob já parou: o valor atual passa a ser a referência
                        # (absorve cliques atrasados, que não são ajuste do jogador)
                        e["ultimo_enviado"] = round(hdg) % 360
                        e["base_pendente"] = False
                        e["suspeitas"] = 0

                    elif (e["ultimo_enviado"] is not None and assentou
                            and diferenca(hdg, e["ultimo_enviado"]) >= TOLERANCIA_JOGADOR):
                        e["suspeitas"] += 1
                        if e["suspeitas"] >= CONFIRMACOES_JOGADOR:
                            e["modo"] = "manual"
                            e["crs_quando_pausou"] = crs
                            e["manual_desde"] = agora
                            e["hdg_manual"] = hdg
                            e["preparando_curva"] = False
                            e["suspeitas"] = 0
                            volta = (f"volta sozinho após {RETOMAR_APOS_S:g}s sem mexer"
                                     if RETOMAR_APOS_S else "aperte H para voltar")
                            registrar(f"Você ajustou o HDG para {hdg:.0f}°. "
                                      f"Sincronização pausada ({volta}).", AMARELO)

                    elif (assentou
                          and diferenca(hdg, alvo) > max(PRECISAO,
                                                         ZONA_MORTA_HDG if CORRIGIR_DESVIO else 0)
                          and alvo != e["alvo_tentado"]):
                        curva = diferenca(hdg, alvo)
                        taxa = d["taxa"] or 1
                        if (REDUZIR_ANTES_DA_CURVA and curva >= CURVA_REDUZIR
                                and taxa > TAXA_CURVA and not e["pausado"]
                                and not TAXA_MANUAL["sim"]):
                            # curva de verdade em alta velocidade: desce direto ANTES de girar
                            t, n = taxa, 0
                            while t > TAXA_CURVA:
                                taxa_menos()
                                t /= 2
                                n += 1
                                time.sleep(0.15)
                            e["momento_taxa"] = time.time()
                            e["estavel_desde"] = None
                            registrar(f"COMANDO SIM_RATE_DECR x{n}: {taxa:g}x -> {t:g}x "
                                      f"(curva de {curva:.0f}° à frente, antes de girar)", AMARELO)
                            d["taxa"] = t
                            time.sleep(0.3)             # deixa a taxa nova assentar
                        e["preparando_curva"] = False
                        e["alvo_tentado"] = alvo
                        _, icp, der, _ = d.get("alvo_det", (crs, 0, 0, alvo))
                        registrar(f"Girando HDG {hdg:.0f}° -> {alvo}° "
                                  f"(CRS {d['alvo_det'][0]:.0f}° {icp:+.0f}° interc. {-der:+.0f}° vento)...")
                        desenhar(e, d, leituras)
                        final, cliques = girar_ate(aq, hdg_inc, hdg_dec, alvo,
                                                   parar=lambda: e["ap_armado"] and ler_ap_ja(aq) is False)
                        vigiar_ap(d, e)             # o giro pode durar segundos
                        e["ultimo_enviado"] = round(final) if final is not None else alvo
                        e["momento_envio"] = time.time()
                        e["base_pendente"] = True   # pega a referência quando o knob parar
                        e["suspeitas"] = 0
                        if curva > CURVA_GRANDE:
                            e["estavel_desde"] = None  # espera a curva terminar
                        ok = final is not None and diferenca(final, alvo) <= PRECISAO
                        if not ok and final is not None and diferenca(final, hdg) >= 5:
                            e["alvo_tentado"] = None    # acabou o tempo no meio da curva: continua girando
                        registrar(f"COMANDO INC/DEC x{cliques}: HDG agora {final:.0f}°"
                                  if final is not None else
                                  f"COMANDO INC/DEC x{cliques}: sem leitura",
                                  VERDE if ok else AMARELO)
                        d = escolher_distancia(completar_vs(ler_tudo(aq, forcar_lento=True)))  # dados frescos
                        tolerar_falha(d, e, time.time())
                        agora = time.time()

                elif e["modo"] == "manual":
                    # se você continua mexendo, o relógio recomeça
                    if diferenca(hdg, e["hdg_manual"]) >= 1:
                        e["hdg_manual"] = hdg
                        e["manual_desde"] = agora
                    if (RETOMAR_QUANDO_CRS_MUDAR
                            and diferenca(crs, e["crs_quando_pausou"]) > MUDANCA_DE_PERNA):
                        voltar_hdg_auto(f"nova perna, CRS {crs:.0f}°")
                    elif RETOMAR_APOS_S and agora - e["manual_desde"] >= RETOMAR_APOS_S:
                        voltar_hdg_auto(f"{RETOMAR_APOS_S:g}s sem você mexer no HDG")

            # ================= 2) Aceleração =================
            taxa = d["taxa"]
            motivo = motivo_da_taxa(d)
            if motivo == "sem dados" and taxa is None and not (e["pausado"] or TAXA_MANUAL["sim"]):
                e["estabilizando"] = motivo     # sem ler a taxa não dá para descer agora: desce quando voltar

            # limite da taxa: menor antes do waypoint e até a curva dele terminar
            if perto and not e["perto_wp"]:
                t_curva = tempo_ate_curva(d)
                quando = f" a {t_curva:.0f}s de voo da curva" if t_curva is not None else ""
                registrar(f"Waypoint {d.get('prox_id') or ''}{quando}: "
                          f"limitando a {TAXA_PERTO_WP}x.", AMARELO)
            elif not perto and e["perto_wp"]:
                registrar(f"Curva do waypoint terminada. Liberado até {TAXA_ALTA}x.", VERDE)
            e["perto_wp"] = perto
            limite = min(TAXA_ALTA, TAXA_PERTO_WP) if perto else TAXA_ALTA
            # curva em andamento em qualquer modo (também NAV, ou sem waypoint conhecido)
            em_curva = (REDUZIR_ANTES_DA_CURVA and not d["chao"] and d["bank"] is not None
                        and abs(d["bank"]) >= BANK_EM_CURVA)
            if em_curva:
                limite = min(limite, TAXA_CURVA)
            lim_desvio = limite_por_desvio(ALARME_ROTA["xtk"]) if not d.get("chao") else None
            if lim_desvio != e.get("lim_desvio"):
                if lim_desvio is not None and (e.get("lim_desvio") is None or lim_desvio < e["lim_desvio"]):
                    registrar(f"{abs(ALARME_ROTA['xtk']):.1f} NM fora da rota: taxa máxima {lim_desvio}x.",
                              AMARELO)
                elif lim_desvio is None:
                    registrar("Perto da rota de novo: taxa liberada.", VERDE)
                e["lim_desvio"] = lim_desvio
            if lim_desvio is not None:
                limite = min(limite, lim_desvio)
            e["limite"] = limite
            # instável em voo: 1x; no chão (táxi) continua valendo 2x
            taxa_instavel = max(TAXA_SEGURA, TAXA_MANOBRA) if d["chao"] else TAXA_SEGURA
            if (TAXA_MANUAL["sim"] or e["pausado"] or d["chao"]
                    or (taxa is not None and taxa <= TAXA_SEGURA)):
                e["estabilizando"] = None
            if TAXA_MANUAL["sim"]:
                pass                                # modo manual: nenhum comando de taxa
            elif e["pausado"]:
                pass                                # pausa: nenhum comando de taxa
            elif taxa is not None and not e["preparando_curva"]:
                # se o simulador perdeu algum comando, insiste até 1x mesmo que a oscilação já tenha passado
                if motivo or e["estabilizando"]:
                    motivo = motivo or e["estabilizando"]
                    e["estavel_desde"] = None
                    if taxa > taxa_instavel and time.time() - e["momento_taxa"] >= ESPERA_APOS_TAXA:
                        # desce direto, com todos os comandos em sequência
                        if not d["chao"]:
                            e["estabilizando"] = motivo
                        t, n = taxa, 0
                        while t > taxa_instavel:
                            taxa_menos()
                            t /= 2
                            n += 1
                            time.sleep(0.15)
                        e["momento_taxa"] = time.time()
                        registrar(f"COMANDO SIM_RATE_DECR x{n}: {taxa:g}x -> {t:g}x "
                                  f"(instável: {motivo})", VERMELHO)
                        registrar(f"   valores: {detalhe_instabilidade(d)}", CINZA)
                        print(f"{datetime.now():%H:%M:%S} instável: {taxa:g}x -> {t:g}x ({motivo}) "
                              f"{detalhe_instabilidade(d)}", flush=True)
                    elif (taxa < TAXA_SEGURA and not d["chao"]   # câmera lenta: volta ao normal
                          and (d.get("ap_algum") or d["ap"] or not EXIGIR_AP)):
                        mudar_taxa(True, f"subindo até {TAXA_SEGURA}x")

                elif taxa > limite:
                    if time.time() - e["momento_taxa"] >= ESPERA_APOS_TAXA:
                        # desce direto até o limite
                        t, n = taxa, 0
                        while t > limite:
                            taxa_menos()
                            t /= 2
                            n += 1
                            time.sleep(0.15)
                        e["momento_taxa"] = time.time()
                        razao = ("fora da rota" if lim_desvio is not None and limite == lim_desvio
                                 else "curva do waypoint" if perto else "em curva" if em_curva else f"limite de {TAXA_ALTA}x")
                        registrar(f"COMANDO SIM_RATE_DECR x{n}: {taxa:g}x -> {t:g}x ({razao})",
                                  AMARELO)

                elif (REDUZIR_ANTES_DA_CURVA and taxa >= TAXA_CURVA and d.get("hdg") is not None
                      and d.get("proa") is not None and not d["chao"] and e["modo"] == "auto"
                      and e.get("em_modo_hdg") and diferenca(d["proa"], d["hdg"]) > CURVA_TERMINOU):
                    # curva em andamento (proa longe do HDG): não sobe a taxa até terminar
                    e["estavel_desde"] = None

                elif esta_estavel(d):
                    e["estavel_desde"] = e["estavel_desde"] or agora
                    espera = tempo_para_subir(taxa)
                    if (agora - e["estavel_desde"] >= espera
                            and taxa < limite):
                        if mudar_taxa(True, f"estável, {taxa:g}x -> {taxa * 2:g}x", VERDE):
                            e["estavel_desde"] = agora  # sobe um degrau por vez
                else:
                    # zona intermediária: mantém a taxa, mas zera a contagem
                    # (precisa ficar estável o tempo todo para subir)
                    e["estavel_desde"] = None

            desenhar(e, d, leituras)
            vigiar_ap(d, e)                 # de novo no fim do ciclo: metade da demora
            time.sleep(INTERVALO)
    except KeyboardInterrupt:
        print("\nEncerrado.")
        PARAR.set()
    finally:
        # ao parar/desconectar: devolve a simulação em 1x (a não ser na taxa manual ou em pausa)
        if not TAXA_MANUAL["sim"] and not e["pausado"]:
            try:
                taxa = ler(aq, "SIMULATION_RATE")
                for _ in range(6):
                    if not isinstance(taxa, (int, float)) or taxa <= 1.01:
                        break
                    taxa_menos()
                    time.sleep(0.3)
                    taxa = ler(aq, "SIMULATION_RATE")
            except Exception:
                pass
        if keyboard is not None:
            try:
                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
        INI["leitor"] = None
        try:
            sm.exit()
        except Exception:
            pass
        ULTIMO["d"], ULTIMO["e"], ULTIMO["painel"] = None, None, None
        AJUSTE_VISTO.update(alt=None, qnh=None, std=None)
        registrar("Desconectado do simulador.", AMARELO)


def rodar_em_segundo_plano():
    """Gerente da sessão: conecta quando a interface pede e volta a esperar ao desconectar."""
    if CONECTAR_AO_ABRIR:
        CONECTAR.set()
    while not PARAR.is_set():
        if not CONECTAR.wait(0.3):
            continue
        CONECTAR.clear()
        DESCONECTAR.clear()
        erro = None
        try:
            main()
        except ConnectionError as ex:
            erro = str(ex)
        except Exception as ex:
            import traceback
            traceback.print_exc()
            erro = f"A conexão caiu: {ex}"
        DESCONECTAR.clear()
        if erro:
            registrar(erro, VERMELHO)
            SESSAO.update(estado="erro", mensagem=erro, desde=None, aviao=None)
        else:
            SESSAO.update(estado="desconectado", desde=None, aviao=None,
                          mensagem="Desconectado. Prepare o próximo voo e conecte de novo.")
        avisar_mudanca()


def pedir_conexao():
    if SESSAO["estado"] in ("conectando", "conectado"):
        return False, "Já está conectado."
    SESSAO.update(estado="conectando", mensagem="Procurando o simulador…")
    CONECTAR.set()
    avisar_mudanca()
    return True, "Conectando…"


def pedir_desconexao():
    if SESSAO["estado"] not in ("conectando", "conectado"):
        return False, "Não está conectado."
    SESSAO["mensagem"] = "Desconectando (voltando para 1x)…"
    DESCONECTAR.set()
    avisar_mudanca()
    return True, "Desconectando…"


def pedir_encerramento():
    """Fecha o programa (botão da interface). O fim do __main__ devolve 1x e desconecta."""
    def encerrar():
        PARAR.set()
        webview = sys.modules.get("webview")     # janela própria: fechar libera o __main__
        for janela in list(getattr(webview, "windows", None) or []):
            try:
                janela.destroy()
            except Exception:
                pass
    threading.Timer(0.5, encerrar).start()       # dá tempo de a resposta chegar à tela
    return True, "Encerrando o FlightBag…"


# ---------------- Escolha do plano (antes de conectar) ----------------
_CACHE_PLNS = {}


def listar_plns(limite=20):
    """Arquivos .PLN encontrados (mais novos primeiro), com origem, destino e distância."""
    pastas = efbd.pastas_de_planos(os.path.dirname(os.path.abspath(__file__)))
    achados = []
    for pasta in pastas:
        try:
            nomes = os.listdir(pasta)
        except OSError:
            continue
        achados += [os.path.join(pasta, n) for n in nomes if n.lower().endswith(".pln")]
    achados = sorted(set(achados), key=lambda c: os.path.getmtime(c), reverse=True)[:limite]
    saida = []
    for c in achados:
        chave = (c, os.path.getmtime(c))
        if chave not in _CACHE_PLNS and len(_CACHE_PLNS) > 60:
            _CACHE_PLNS.clear()                      # não deixa o cache crescer sem limite
        if chave not in _CACHE_PLNS:
            try:
                p = efbd.ler_pln(c)
                _CACHE_PLNS[chave] = {"origem": p["origem"], "destino": p["destino"],
                                      "distancia_nm": p["distancia_nm"], "fixos": len(p["fixos"]),
                                      "cruzeiro_ft": p["cruzeiro_ft"], "erro": None}
            except Exception as ex:
                _CACHE_PLNS[chave] = {"erro": str(ex)}
        saida.append(dict(_CACHE_PLNS[chave], arquivo=c, nome=os.path.basename(c),
                          pasta=os.path.basename(os.path.dirname(c)), salvo_em=chave[1]))
    return saida


def aplicar_escolha_plano(tipo, arquivo=None, destino=None, salvar=True):
    """Define de onde vem o plano/destino do voo. Devolve (ok, mensagem)."""
    global DESTINO_LAT, DESTINO_LON, DESTINO_MANUAL
    if tipo not in ("simbrief", "pln", "destino", "gps"):
        return False, "Opção desconhecida."
    msg = ""
    if tipo == "pln":
        validos = {x["arquivo"] for x in listar_plns(50)}
        if arquivo not in validos:
            return False, "Arquivo .PLN não encontrado. Salve o plano no EFB e atualize a lista."
        PLANO_PLN.update(arquivo=None, mtime=None)          # força reler o arquivo escolhido
        msg = f"Plano do arquivo {os.path.basename(arquivo)}."
    if tipo == "destino":
        icao = re.sub(r"[^A-Z0-9]", "", (destino or "").upper())[:4]
        if not BASE.pronta:
            garantir_bases()                       # carrega agora (desconectado não carrega sozinho)
            for _ in range(150):
                if BASE.pronta or BASE.estado == "erro":
                    break
                time.sleep(0.1)
        if not BASE.pronta:
            return False, ("Não consegui carregar a base de aeroportos: " + BASE.erro if BASE.estado == "erro"
                           else "A base de aeroportos ainda está baixando. Tente de novo em instantes.")
        ap = BASE.aeroportos.get(icao)
        if not ap:
            return False, f"Aeroporto {icao or '?'} não encontrado."
        DESTINO_LAT, DESTINO_LON, DESTINO_MANUAL = ap["lat"], ap["lon"], icao
        destino = icao
        msg = f"Destino {icao} ({ap.get('nome') or ''})."
    else:
        DESTINO_LAT = DESTINO_LON = None
        DESTINO_MANUAL = ""
    if tipo == "simbrief":
        msg = ("Plano do SimBrief." if plano["dados"] else
               "SimBrief escolhido: carregue o plano com seu usuário/Pilot ID.")
    if tipo == "gps":
        msg = "Sem plano: usa o que o GPS/FMS do avião informar."
    PLANO_ESCOLHA.update(tipo=tipo, arquivo=arquivo if tipo == "pln" else None,
                         destino=destino if tipo == "destino" else None,
                         versao=PLANO_ESCOLHA["versao"] + 1)
    if tipo == "pln":
        try:
            obter_pln()                                 # já mostra origem/destino do arquivo
        except Exception:
            pass
    if salvar:
        try:
            salvar_ajustes()
        except Exception:
            pass
    registrar(f"Plano do voo: {msg}", VERDE)
    return True, msg


def restaurar_escolha_plano():
    """Na abertura: refaz a escolha salva (o destino manual espera a base de aeroportos)."""
    pe = dict(PLANO_ESCOLHA)
    if pe["tipo"] == "destino" and not DADOS_BAIXADOS["ok"]:
        return                                   # resolve ao conectar (sem carregar nada agora)
    if pe["tipo"] == "destino":
        for _ in range(240):
            if BASE.pronta or BASE.estado == "erro" or PARAR.is_set():
                break
            time.sleep(0.5)
    if pe["tipo"] == "pln" and not (pe.get("arquivo") and os.path.exists(pe["arquivo"])):
        pe["tipo"] = "gps"
    try:
        ok, _ = aplicar_escolha_plano(pe["tipo"], pe.get("arquivo"), pe.get("destino"), salvar=False)
        if not ok:
            aplicar_escolha_plano("gps", salvar=False)
    except Exception:
        pass


def resumo_voo():
    """Tudo o que a tela Voo precisa: sessão, plano escolhido e opções."""
    dp = plano["dados"] or {}
    pln = PLANO_PLN.get("dados") or {}
    return {
        "sessao": dict(SESSAO),
        "escolha": dict(PLANO_ESCOLHA),
        "simbrief": {"usuario": SIMBRIEF_USUARIO, "carregado": bool(plano["dados"]),
                     "origem": dp.get("origem"), "destino": dp.get("destino"),
                     "distancia_nm": dp.get("distancia_nm"), "erro": plano.get("erro")},
        "pln": {"arquivo": os.path.basename(PLANO_PLN["arquivo"]) if PLANO_PLN.get("arquivo") else None,
                "origem": pln.get("origem"), "destino": pln.get("destino"),
                "distancia_nm": pln.get("distancia_nm")},
        "destino": {"icao": DESTINO_MANUAL or None, "lat": DESTINO_LAT, "lon": DESTINO_LON},
        "parada": {"modo": PONTO_PARADA["modo"], "nome": PONTO_PARADA["nome"] or None,
                   "fonte": PONTO_PARADA["fonte"] or None, "nm": PONTO_PARADA_NM,
                   "qtd": PONTO_PARADA["qtd"] or None, "total": len(fixos_da_rota()),
                   "rampa": CHEGADA_POR_RAMPA, "dist_menu": DISTANCIA_MENU_NM,
                   "reserva": DISTANCIA_RESERVA_NM},
        "base_pronta": BASE.pronta,
        "opcoes": {"taxa_manual": TAXA_MANUAL["sim"], "coleta": bool(USAR_WEB),
                   "verificar_ap": VERIFICAR_AP, "ap_pausar": bool(AP_PAUSAR),
                   "verificar_rota": VERIFICAR_ROTA,
                   "verificar_stall": VERIFICAR_STALL,
                   "desacelerar_desvio": bool(REDUZIR_POR_DESVIO or DESVIO_PAUSAR)},
        "endereco": ULTIMO.get("endereco_web"),
        "versao": VERSAO,
    }


def ajustes_para_web():
    campos = []
    for grupo, nome, rotulo, passo, minimo, maximo, _ in AJUSTAVEIS:
        campos.append({"grupo": grupo, "nome": nome, "rotulo": rotulo, "valor": obter(nome),
                       "passo": None if isinstance(passo, tuple) else passo,
                       "opcoes": list(passo) if isinstance(passo, tuple) else None,
                       "min": minimo, "max": maximo, "tipo": "numero"})
    for grupo, nome, rotulo in BOOLEANOS:
        campos.append({"grupo": grupo, "nome": nome, "rotulo": rotulo, "valor": bool(obter(nome)),
                       "tipo": "booleano"})
    return {"campos": campos}


def ajustes_do_web(valores):
    """Aplica {nome: valor} vindos da interface. Devolve (aplicados, erros)."""
    itens = {a[1]: a for a in AJUSTAVEIS}
    booleanos = {b[1] for b in BOOLEANOS}
    aplicados, erros = [], []
    for nome, valor in (valores or {}).items():
        if nome in booleanos:
            definir(nome, bool(valor))
            aplicados.append(nome)
        elif nome in itens:
            v = converter(valor, itens[nome])
            if v is None:
                erros.append(nome)
            else:
                definir(nome, v)
                aplicados.append(nome)
        else:
            erros.append(nome)
    if aplicados:
        try:
            salvar_ajustes()
        except Exception:
            pass
    return aplicados, erros


def abrir_interface(url):
    """Janela própria (pywebview, se instalado) ou o navegador padrão. Devolve True se bloqueou
    até a janela fechar (pywebview)."""
    try:
        import webview                                   # pip install pywebview (opcional)
    except ImportError:
        webview = None
    if webview is not None:
        try:
            webview.create_window("Fsbot — Piloto auxiliar", url, width=1300, height=850,
                                  min_size=(900, 600))
            webview.start()                              # volta quando a janela fecha
            return True
        except Exception as ex:
            print(f"Não consegui abrir a janela própria ({ex}). Usando o navegador.")
    import webbrowser
    webbrowser.open(url)
    return False


def ja_esta_aberto():
    """True se outro FlightBag já responde na porta (abrir o atalho duas vezes)."""
    import http.client
    try:
        c = http.client.HTTPConnection("127.0.0.1", PORTA_WEB, timeout=2)
        c.request("GET", "/api/voo")
        r = c.getresponse()
        return r.status == 200 and "escolha" in json.loads(r.read())
    except Exception:
        return False


if __name__ == "__main__":
    print(f"FlightBag versão {VERSAO}", flush=True)
    n = carregar_ajustes()
    if n:
        print(f"{n} ajuste(s) carregado(s) de {ARQUIVO_AJUSTES}")
    if ja_esta_aberto():
        print("O FlightBag já está aberto: mostrando a interface.", flush=True)
        import webbrowser
        webbrowser.open(f"http://localhost:{PORTA_WEB}/")
        sys.exit(0)
    # jeito novo: a interface abre primeiro; a conexão é pedida pelo botão "Conectar"
    coleta = USAR_WEB
    if not ligar_coleta() and SEM_JANELA:  # o servidor é a própria interface
        avisar_na_tela(f"A porta {PORTA_WEB} está ocupada por outro programa, então a interface "
                       "não abre.\n\nFeche o outro programa, ou reinicie o PC, e tente de novo.")
        sys.exit(1)
    if not coleta:
        desligar_coleta()
    restaurar_escolha_plano()
    trabalho = threading.Thread(target=rodar_em_segundo_plano, daemon=True)
    trabalho.start()
    ATC.iniciar(PARAR)
    url = f"http://localhost:{PORTA_WEB}/"
    print(f"\nInterface: {url}   (tablet: {ULTIMO.get('endereco_web') or '---'})")
    print("Prepare o voo e clique em Conectar. Ctrl+C aqui encerra o programa.\n")
    try:
        com_janela = INTERFACE == "web" and abrir_interface(url)   # não chamar de "janela": é uma função
        while not com_janela and not PARAR.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    if SESSAO["estado"] in ("conectando", "conectado"):
        print("\nEncerrando: voltando a simulação para 1x e desconectando…", flush=True)
    DESCONECTAR.set()                      # devolve 1x e desconecta, se estiver conectado
    for _ in range(40):
        if SESSAO["estado"] not in ("conectando", "conectado"):
            break
        time.sleep(0.1)
    PARAR.set()
    trabalho.join(timeout=2)
    print("Encerrado.", flush=True)
    os._exit(0)                            # não espera conexões/threads que ficaram abertas
