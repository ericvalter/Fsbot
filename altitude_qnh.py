"""
Altitude selecionada no piloto automático e pressão do altímetro (QNH).

- Comandos: troca a altitude ou o QNH e confere, nos ciclos seguintes, se o avião aceitou.
- Gatilhos: guarda a troca para depois de o avião passar por um ponto.
- PassagemSTD e VoltaQNH: percebem a hora de passar o altímetro para STD na subida e de
  voltar ao QNH do destino na descida.

Os Airbus da iniBuilds (A321LR, A400M...) ignoram o evento padrão de altitude: nesses aviões
o valor é escrito no knob do próprio avião ("L:INI_ALTITUDE_DIAL").

Tudo que fala com o simulador (classe Comandos) é chamado só pela thread do laço principal.
"""
import math
import threading
import time

ALT_MIN, ALT_MAX = 100, 49000       # pés
QNH_MIN, QNH_MAX = 940.0, 1060.0    # hPa
HPA_POR_INHG = 33.8639

# aviões da iniBuilds com o knob próprio de altitude (pedaços do TITLE / ATC_MODEL)
NOMES_INI = ("A321", "A21N", "A400M")
OUTROS_FABRICANTES = ("FENIX", "FNX", "FSLABS", "FLIGHTSIMLABS", "FLYBYWIRE", "A32NX",
                      "LATINVFR", "HEADWIND")
KNOB_ALT = "INI_ALTITUDE_DIAL"              # pés
MODO_BARO = "XMLVAR_Baro1_Mode"             # 0 = QNH, 1 = QFE, 2 ou 3 = STD
SAIR_DO_STD = "INI_1_ALTIMETER_PUSH_COMMAND"    # apertar o botão do altímetro: STD -> QNH
IR_PARA_STD = "INI_1_ALTIMETER_PULL_COMMAND"    # puxar o botão do altímetro: QNH -> STD
STD_HPA = 1013.25
STD_MIN, STD_MAX = 1000, 45000      # pés: limites da altitude em que passa para STD
DESCIDA_FPM = -300                  # descendo mais rápido que isto...
DESCIDA_FT = 300                    # ... e já tendo descido isto = descida de verdade
METAR_FOLGA_HPA = 4                 # METAR do destino mais longe que isto da pressão do simulador não vale
STD_REARMA_FT = 1500                # a troca para STD muda a altitude indicada em até ~1000 pés

ESPERA_CONFIRMAR_S = 2.5    # s reais até decidir que o avião não aceitou
TENTATIVAS = 2
PASSOU_PERTO_NM = 5.0       # só vale como "passou pelo ponto" se chegou a menos disso dele
AFASTOU_NM = 0.5            # ... e depois se afastou isto
SALTO_NM = 30.0             # distância que só cresce assim num salto de posição (menu, novo voo)


def usa_knob_ini(nome_aviao):
    nome = (nome_aviao or "").upper()
    return any(n in nome for n in NOMES_INI) and not any(f in nome for f in OUTROS_FABRICANTES)


def numero(v):
    """'1013,2' ou 1013.2 -> float; None se vazio; ValueError se não é número."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    n = float(v.strip().replace(",", ".") if isinstance(v, str) else v)
    if not math.isfinite(n):
        raise ValueError
    return n


def validar(altitude, qnh):
    """Confere os valores digitados. Devolve (altitude em pés ou None, QNH em hPa ou None, erro)."""
    try:
        alt = numero(altitude)
    except (TypeError, ValueError):
        return None, None, "Altitude inválida: digite em pés (ex.: 8000)."
    try:
        q = numero(qnh)
    except (TypeError, ValueError):
        return None, None, "QNH inválido: digite em hPa (ex.: 1013) ou inHg (ex.: 29.92)."
    if alt is None and q is None:
        return None, None, "Digite a altitude ou o QNH."
    if alt is not None:
        alt = int(round(alt / 100.0) * 100)
        if not ALT_MIN <= alt <= ALT_MAX:
            return None, None, f"Altitude fora do permitido ({ALT_MIN} a {ALT_MAX} pés)."
    if q is not None:
        if 27 <= q <= 32:
            q *= HPA_POR_INHG               # digitado em polegadas de mercúrio
        q = round(q, 2)
        if not QNH_MIN <= q <= QNH_MAX:
            return None, None, f"QNH fora do permitido ({QNH_MIN:g} a {QNH_MAX:g} hPa)."
    return alt, q, None


def descrever(alt, qnh):
    partes = []
    if alt is not None:
        partes.append(f"altitude {alt} pés")
    if qnh is not None:
        partes.append(f"QNH {qnh:.0f} hPa ({qnh / HPA_POR_INHG:.2f} inHg)")
    return " e ".join(partes)


class Gatilhos:
    """Trocas guardadas para depois de um ponto. A tela acrescenta e apaga; o laço verifica."""
    LIMITE = 20

    def __init__(self):
        self._trava = threading.Lock()
        self._lista = []
        self._proximo_id = 1

    def acrescentar(self, ponto, alt, qnh):
        """ponto = {nome, lat, lon}. Devolve (ok, mensagem)."""
        with self._trava:
            if len(self._lista) >= self.LIMITE:
                return False, "Já há gatilhos demais. Apague algum."
            # o mesmo ponto com o mesmo tipo de troca: o novo substitui o antigo
            for g in list(self._lista):
                if g["nome"] == ponto["nome"]:
                    if alt is not None:
                        g["alt"] = None
                    if qnh is not None:
                        g["qnh"] = None
                    if g["alt"] is None and g["qnh"] is None:
                        self._lista.remove(g)
            self._lista.append({"id": self._proximo_id, "nome": ponto["nome"], "lat": ponto["lat"],
                                "lon": ponto["lon"], "alt": alt, "qnh": qnh, "dist": None,
                                "maior": None, "menor": None, "aproximou": False, "longe_avisado": False})
            self._proximo_id += 1
        return True, f"Depois de passar por {ponto['nome']}: {descrever(alt, qnh)}."

    def apagar(self, id_):
        with self._trava:
            antes = len(self._lista)
            self._lista = [g for g in self._lista if g["id"] != id_]
            return len(self._lista) < antes

    def limpar(self):
        with self._trava:
            n, self._lista = len(self._lista), []
            return n

    def para_web(self):
        with self._trava:
            return [{k: g[k] for k in ("id", "nome", "alt", "qnh", "dist")} for g in self._lista]

    def verificar(self, distancia, ja_passou):
        """Um ciclo, com o avião no ar. distancia(g) = NM até o ponto ou None;
        ja_passou(g) = True/False pela ordem da rota, ou None se o ponto não está na rota ativa.
        Devolve (disparados, passaram_longe) e tira da lista os disparados."""
        disparados, longe = [], []
        with self._trava:
            for g in list(self._lista):
                dist = distancia(g)
                if dist is None:
                    continue
                anterior, g["dist"] = g["dist"], dist
                if anterior is not None and abs(dist - anterior) > SALTO_NM:
                    g["maior"] = g["menor"] = dist      # a posição pulou: começa de novo
                    g["aproximou"] = False
                    continue
                g["maior"] = dist if g["maior"] is None else max(g["maior"], dist)
                if not g["aproximou"]:      # criado já se afastando do ponto: espera voltar para ele
                    g["menor"] = dist
                    g["aproximou"] = g["maior"] - dist >= AFASTOU_NM
                    continue
                g["menor"] = min(g["menor"], dist)
                if dist < g["menor"] + AFASTOU_NM or ja_passou(g) is False:
                    continue
                if g["menor"] <= PASSOU_PERTO_NM:
                    disparados.append(g)
                    self._lista.remove(g)
                elif ja_passou(g) and dist > g["menor"] + 5 and not g["longe_avisado"]:
                    g["longe_avisado"] = True
                    longe.append(g)
        return disparados, longe


class PassagemSTD:
    """Diz, uma vez por subida, quando o avião passou da altitude escolhida. Depois não insiste:
    se o jogador voltar ao QNH lá em cima, vale o dele até descer e subir de novo."""

    def __init__(self):
        self._limite = None
        self.rearmar()

    def rearmar(self):
        self._feito, self._vistas, self._abaixo = False, 0, False

    def passou(self, alt_indicada, limite, descendo=False):
        """limite em pés, ou None com a função desligada. True na hora de mudar."""
        if limite != self._limite:          # ligou, desligou ou mudou a altitude: começa de novo
            self._limite = limite
            self.rearmar()
        if limite is None or alt_indicada is None:
            return False
        if alt_indicada < limite:
            self._vistas = 0
            self._abaixo = True
            if alt_indicada < limite - STD_REARMA_FT:
                self._feito = False
            return False
        if descendo and not self._abaixo:   # conectou ou ligou no meio da descida: não é subida
            self._vistas = 0
            return False
        self._vistas += 1                   # duas leituras: uma isolada pode ser erro
        if self._feito or self._vistas < 2:
            return False
        self._feito = True
        return True


class VoltaQNH:
    """Diz, uma vez por descida, quando o avião passou para baixo da altitude escolhida.
    Só arma depois de ver o avião acima dela, ou depois do STD automático da subida: assim o
    1013 com que alguns aviões começam o voo não é confundido com STD."""

    def __init__(self):
        self._limite = None
        self.desarmar()

    def desarmar(self):
        self._armado, self._topo, self._vistas = False, None, 0

    def armar(self):
        self._armado = True

    def passou(self, alt_indicada, alt_real, vs, limite):
        """alt_real (sem altímetro) mede quanto desceu: a indicada pula na troca para STD."""
        if limite != self._limite:
            self._limite, self._vistas = limite, 0
        if limite is None or None in (alt_indicada, alt_real, vs):
            return False
        self._topo = alt_real if self._topo is None else max(self._topo, alt_real)
        if alt_indicada >= limite:
            self._armado, self._vistas = True, 0
            return False
        if not self._armado or vs > DESCIDA_FPM or self._topo - alt_real < DESCIDA_FT:
            self._vistas = 0
            return False
        self._vistas += 1
        if self._vistas < 2:
            return False
        self.desarmar()
        return True


def escolher_qnh(metar, simulador):
    """QNH para a descida: o METAR do destino, ou a pressão do simulador onde o avião está se o
    METAR falta ou não combina com ela (clima do simulador diferente do real).
    Devolve (hPa ou None, de onde veio)."""
    metar, simulador = [v if isinstance(v, (int, float)) and QNH_MIN <= v <= QNH_MAX else None
                        for v in (metar, simulador)]
    if metar is not None and (simulador is None or abs(metar - simulador) <= METAR_FOLGA_HPA):
        return metar, "METAR"
    return simulador, "simulador"


class Comandos:
    """Manda a altitude e o QNH ao simulador e confere a resposta sem parar o laço."""

    def __init__(self, sm, ae, avisar, criar_pedido=None):
        if criar_pedido is None:
            from SimConnect.RequestList import Request
            criar_pedido = Request
        self._novo = lambda nome, unidade, gravar=False: criar_pedido(
            (nome, unidade), sm, _time=50, _settable=gravar)
        self._ae = ae
        self._avisar = avisar               # avisar(texto, "ok" | "meio" | "ruim")
        self._baro = self._novo(b"KOHLSMAN SETTING MB:1", b"Millibars")
        self._alt = self._novo(b"AUTOPILOT ALTITUDE LOCK VAR", b"Feet")
        self._indicada = self._novo(b"INDICATED ALTITUDE", b"Feet")
        self._knob = self._knob_gravar = self._modo = self._sair_std = self._ir_std = None
        self.pendentes = {}                 # "alt"/"qnh" -> troca esperando confirmação
        self.alt = self.qnh = self.std = None
        self._vez = 0

    def trocar_aviao(self, nome):
        """Chamar ao conectar e quando o avião muda."""
        self.pendentes.clear()
        self.alt = self.qnh = self.std = None
        self._knob = self._knob_gravar = self._modo = self._sair_std = self._ir_std = None
        if usa_knob_ini(nome):
            self._knob = self._novo(b"L:" + KNOB_ALT.encode(), b"Number")
            self._knob_gravar = self._novo(b"L:" + KNOB_ALT.encode(), b"Number", True)
            self._modo = self._novo(b"L:" + MODO_BARO.encode(), b"Number")
            self._sair_std = self._novo(b"L:" + SAIR_DO_STD.encode(), b"Number", True)
            self._ir_std = self._novo(b"L:" + IR_PARA_STD.encode(), b"Number", True)

    @staticmethod
    def _ler(pedido):
        try:
            v = pedido.value
        except Exception:
            return None
        return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None

    def ler_altitude(self):
        self.alt = self._ler(self._knob or self._alt)

    def _ler_qnh(self):
        self.qnh = self._ler(self._baro)
        if self._modo is not None:
            modo = self._ler(self._modo)
            self.std = None if modo is None else modo > 1.5

    def pedir(self, alt, qnh, motivo, depois_alt=None):
        """Começa a troca. Uma troca nova do mesmo tipo substitui a que estava esperando.
        depois_alt(altitude, motivo): chamado quando o avião confirma a altitude."""
        for tipo, alvo in (("alt", alt), ("qnh", qnh)):
            if alvo is not None:
                self.pendentes[tipo] = {"alvo": alvo, "motivo": motivo, "envios": 0, "ate": 0.0,
                                        "depois": depois_alt if tipo == "alt" else None}
                self._enviar(tipo)

    def ler_indicada(self):
        return self._ler(self._indicada)

    def pedir_std(self, motivo):
        """Altímetro em STD: nos Airbus puxa o botão; nos outros, 1013,25 hPa. Devolve False se
        já estava. Substitui um QNH que ainda esperava confirmação."""
        self._ler_qnh()
        if "qnh" not in self.pendentes and self._em_std():
            return False
        self.pendentes["qnh"] = {"alvo": STD_HPA, "motivo": motivo, "envios": 0, "ate": 0.0,
                                 "depois": None, "std": True}
        self._enviar("qnh")
        return True

    def em_std(self):
        """Leitura na hora: o altímetro está em STD?"""
        self._ler_qnh()
        return self._em_std()

    def _em_std(self):
        if self._ir_std is not None:
            return bool(self.std)
        return self.qnh is not None and abs(self.qnh - STD_HPA) <= 0.6

    def _enviar(self, tipo):
        p = self.pendentes[tipo]
        p["envios"] += 1
        p["ate"] = time.time() + ESPERA_CONFIRMAR_S
        try:
            if tipo == "alt":
                if self._knob_gravar is not None:
                    self._knob_gravar.value = float(p["alvo"])
                else:
                    self._ae.find("AP_ALT_VAR_SET_ENGLISH")(int(p["alvo"]))
            elif p.get("std") and self._ir_std is not None:
                self._ir_std.value = 1.0
            else:
                self._ler_qnh()
                if self.std:                # em STD o altímetro ignora o QNH
                    self._sair_std.value = 1.0
                    time.sleep(0.3)
                self._ae.find("KOHLSMAN_SET")(int(round(p["alvo"] * 16)))
        except Exception as ex:
            print(f"altitude_qnh: falha ao enviar {tipo}={p['alvo']}: {ex}", flush=True)

    def ciclo(self):
        """Todo ciclo do laço: confere o que foi pedido; sem pedido, lê de vez em quando."""
        self._vez += 1
        if not self.pendentes:
            if self._vez % 10 == 0:
                self.ler_altitude()
            elif self._vez % 10 == 5:
                self._ler_qnh()
            return
        for tipo, p in list(self.pendentes.items()):
            if tipo == "alt":
                self.ler_altitude()
                lido, folga = self.alt, 50
                txt = f"Altitude selecionada: {p['alvo']} pés"
            else:
                self._ler_qnh()
                lido, folga = self.qnh, 0.6
                txt = f"QNH: {p['alvo']:.0f} hPa ({p['alvo'] / HPA_POR_INHG:.2f} inHg)"
                if p.get("std"):
                    txt, lido = "Altímetro em STD", STD_HPA if self._em_std() else None
                elif self.std:
                    lido = None
            # o primeiro ciclo depois do envio pode trazer a leitura antiga: só compara com o alvo
            if lido is not None and abs(lido - p["alvo"]) <= folga:
                del self.pendentes[tipo]
                self._avisar(f"{txt} ({p['motivo']}).", "ok")
                if p["depois"]:
                    p["depois"](p["alvo"], p["motivo"])
            elif time.time() >= p["ate"]:
                if p["envios"] < TENTATIVAS:
                    self._enviar(tipo)
                else:
                    del self.pendentes[tipo]
                    self._avisar(f"ATENÇÃO: {txt} NÃO confirmado ({p['motivo']}). "
                                 "Confira no avião e ajuste à mão.", "ruim")
