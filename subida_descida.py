"""
Inicia a subida ou a descida até a altitude já selecionada no piloto automático.

O seletor de altitude sozinho não tira o avião do nivelado: é preciso trocar o modo vertical.
- Citation e outros com piloto automático padrão: FLC (o avião segura a velocidade e sobe ou desce).
- A321LR e A400M (iniBuilds): apertar o botão de altitude = CLB/DES, que seguem o FMC. Isso só existe
  com o lateral em NAV. Em HDG o programa puxa o botão (OP CLB/OP DES), a única opção do avião.

Depois de mandar, confere se o avião começou mesmo a ir para o lado certo. No teste, tenta um
comando de cada vez até achar o que funciona, e o que funcionou fica guardado para aquele avião.

Nunca usa V/S de propósito: V/S não protege a velocidade e pode levar a stall numa subida.
Tudo aqui é chamado só pela thread do laço principal.
"""
import math
import time

from altitude_qnh import NOMES_INI, usa_knob_ini

# nome guardado -> (tipo, variável ou evento, texto para a tela)
COMANDOS = {
    "puxar": ("L", "INI_FCU_ALTITUDE_PULL_COMMAND", "puxar o botão de altitude (OP CLB/OP DES)"),
    "apertar": ("L", "INI_FCU_ALTITUDE_PUSH_COMMAND", "apertar o botão de altitude (CLB/DES)"),
    "flc": ("K", "FLIGHT_LEVEL_CHANGE_ON", "FLC"),
    "flc_botao": ("K", "FLIGHT_LEVEL_CHANGE", "botão FLC"),
}
CANDIDATOS_INI = ("apertar", "puxar", "flc")
CANDIDATOS_PADRAO = ("flc", "flc_botao")

DIFERENCA_MIN_FT = 300      # mais perto que isto da altitude selecionada: nada a iniciar
VS_ANDANDO = 300            # pés/min na direção certa = está subindo/descendo
AVANCO_FT = 40              # ... e andou isto desde o comando
OLHAR_S = 20                # já indo para o lado certo: vigia por isto se ele não nivela antes da hora
RESPOSTA_S = 25             # tempo de voo até decidir que o comando não funcionou
RESPOSTA_MIN_REAL_S = 5     # ... e no mínimo isto de relógio (simulação acelerada)


def chave(nome_aviao):
    """Com que nome o comando que funcionou fica guardado (a pintura não muda o avião)."""
    nome = (nome_aviao or "avião").upper()
    if usa_knob_ini(nome):
        return "A321" if "A21N" in nome else next(n for n in NOMES_INI if n in nome)
    return nome[:40]


class SubidaDescida:
    def __init__(self, sm, ae, avisar, guardados, guardar, criar_pedido=None):
        """guardados: {avião: comando}; guardar(): salva os ajustes."""
        if criar_pedido is None:
            from SimConnect.RequestList import Request
            criar_pedido = Request
        self._novo = lambda nome, unidade, gravar=False: criar_pedido(
            (nome, unidade), sm, _time=50, _settable=gravar)
        self._ae, self._avisar = ae, avisar
        self._guardados, self._guardar = guardados, guardar
        self._alt = self._novo(b"INDICATED ALTITUDE", b"Feet")   # a do altímetro: é a que o AP segue
        self._rampa = self._novo(b"AUTOPILOT GLIDESLOPE HOLD", b"Bool")
        self._aprox = self._novo(b"AUTOPILOT APPROACH HOLD", b"Bool")
        self._flc = self._novo(b"AUTOPILOT FLIGHT LEVEL CHANGE", b"Bool")
        self.trocar_aviao("")

    def trocar_aviao(self, nome):
        self.pedido = None
        self.chave = chave(nome)
        self.airbus = usa_knob_ini(nome)
        self.candidatos = CANDIDATOS_INI if self.airbus else CANDIDATOS_PADRAO
        self._botoes, self._aps, self._appr = {}, [], None
        self._nav, self._gerenciado = [], None
        self._zero_e_hdg = self.chave == "A321"     # no A400M não há prova de que estas variáveis existam
        if self.airbus:
            for c in self.candidatos:
                tipo, var, _ = COMANDOS[c]
                if tipo == "L":
                    self._botoes[c] = self._novo(b"L:" + var.encode(), b"Number", True)
            self._aps = [self._novo(b"L:" + v, b"Number") for v in (b"INI_ap1_on", b"INI_ap2_on")]
            self._appr = self._novo(b"L:INI_APPROACH_BUTTON", b"Number")
            self._nav = [self._novo(b"L:" + v, b"Number") for v in (b"INI_FCU_HDG_DOT", b"INI_FCU_HDG_DASHED")]
            self._gerenciado = self._novo(b"L:INI_FCU_ALT_DOT", b"Number")   # bolinha ao lado da altitude

    @staticmethod
    def _ler(pedido):
        try:
            v = pedido.value
        except Exception:
            return None
        return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None

    def _ligado(self, pedido):
        return pedido is not None and (self._ler(pedido) or 0) > 0.5

    def _chave_guardar(self):
        # nos Airbus vale só o teste feito fora do HDG: em HDG o avião não aceita CLB/DES
        return self.chave + " NAV" if self.airbus else self.chave

    def guardado(self):
        c = self._guardados.get(self._chave_guardar())
        return c if c in self.candidatos else None

    def _em_hdg(self):
        """True só com certeza de que o lateral está em HDG/TRK (Airbus)."""
        if not self._zero_e_hdg:
            return False
        lidos = [self._ler(v) for v in self._nav]
        return None not in lidos and all(v < 0.5 for v in lidos)

    def _montar_fila(self, teste):
        if self.airbus and self._em_hdg():
            return ["puxar"]
        melhor = self.guardado() or self.candidatos[0]
        if teste:                               # começa pelo que já funcionou
            return sorted(self.candidatos, key=lambda c: c != melhor)
        return ["apertar", "puxar"] if melhor == "apertar" else [melhor]

    def para_web(self):
        c = self.guardado()
        return {"comando": COMANDOS[c][2] if c else None, "airbus": self.airbus,
                "andamento": bool(self.pedido), "testando": bool(self.pedido and self.pedido["teste"])}

    def cancelar(self):
        self.pedido = None

    def pedir(self, alvo, motivo, teste=False):
        """alvo = altitude que já está selecionada. O laço faz o resto em ciclo()."""
        self.pedido = {"alvo": alvo, "motivo": motivo, "teste": teste, "fila": None, "hdg": False,
                       "comando": None, "sim": None, "real": time.time(), "alt": None}

    def _impedimento(self, d, altura, altura_min):
        if d.get("chao") is not False:
            return "o avião está no chão"
        if not d.get("ap_algum") and not any(self._ligado(p) for p in self._aps):
            return "o piloto automático está desligado"
        if not isinstance(altura, (int, float)) or altura < altura_min:
            return f"o avião está a menos de {altura_min:.0f} pés do solo"
        if (d.get("rampa_capturada") or self._ligado(self._rampa) or self._ligado(self._aprox)
                or self._ligado(self._appr)):
            return "a aproximação está armada ou capturada"
        return None

    def _terminar(self, texto, cor):
        self.pedido = None
        self._avisar(texto, cor)

    def _mandar(self, comando):
        tipo, nome, _ = COMANDOS[comando]
        if tipo == "L":
            botao = self._botoes[comando]
            if self._ligado(botao):             # o avião não soltou o botão da última vez
                botao.value = 0.0
                time.sleep(0.2)
            botao.value = 1.0
        elif comando == "flc_botao" and self._ligado(self._flc):
            return                              # é liga/desliga: já ligado, não desliga
        else:
            self._ae.find(nome)()

    def ciclo(self, d, ler_altura, altura_min, antes_de_mandar):
        """Todo ciclo do laço. ler_altura() = pés acima do solo; antes_de_mandar() reduz a taxa."""
        p = self.pedido
        if p is None:
            return
        alt, vs = self._ler(self._alt), d.get("vs")
        if alt is None or not isinstance(vs, (int, float)):
            if time.time() - p["real"] > 15:
                self._terminar("ATENÇÃO: sem leitura da altitude, não iniciei a subida/descida.", "ruim")
            return
        falta = p["alvo"] - alt
        lado = 1 if falta > 0 else -1
        manobra = "subida" if lado > 0 else "descida"
        destino = f"{p['alvo']} pés ({p['motivo']})"
        if abs(falta) < DIFERENCA_MIN_FT:
            if p["teste"]:
                self._terminar(f"Teste: o avião já está perto de {p['alvo']} pés. Selecione uma altitude "
                               "a pelo menos 1000 pés e teste de novo.", "meio")
            self.pedido = None
            return
        if p["sim"] is None:
            p["sim"] = d.get("tempo_sim")
        real = time.time() - p["real"]
        voo = d["tempo_sim"] - p["sim"] if None not in (d.get("tempo_sim"), p["sim"]) else real
        certo = vs * lado >= VS_ANDANDO
        if p["comando"] is None:
            if certo:
                if p.get("anterior"):           # o comando de antes respondeu, só que devagar
                    p["comando"] = p.pop("anterior")
                elif p["teste"]:
                    self._terminar(f"Teste: o avião já está em {manobra}. Espere nivelar e teste de novo.", "meio")
                elif voo >= OLHAR_S:            # segue no modo em que já estava
                    self.pedido = None
                return
            motivo = self._impedimento(d, ler_altura(), altura_min)
            if motivo:
                self._terminar(f"ATENÇÃO: não iniciei a {manobra} para {destino}: {motivo}.", "ruim")
                return
            antes_de_mandar()
            if p["fila"] is None:               # decide agora: o lateral pode ter mudado desde o pedido
                p["fila"] = self._montar_fila(p["teste"])
                p["hdg"] = self.airbus and p["fila"] == ["puxar"] and self._em_hdg()
            p["comando"] = p["fila"].pop(0)
            p.update(sim=d.get("tempo_sim"), real=time.time(), alt=alt)
            texto = COMANDOS[p["comando"]][2]
            print(f"subida_descida: {self.chave} {p['comando']} alt={alt:.0f} vs={vs:.0f} alvo={p['alvo']}", flush=True)
            try:
                self._mandar(p["comando"])
            except Exception as ex:
                print(f"subida_descida: falha em {p['comando']}: {ex}", flush=True)
            self._avisar(f"{'Teste: ' if p['teste'] else ''}{texto} para a {manobra} até {destino}."
                         + (" Em HDG o avião não aceita CLB/DES: ponha em NAV para seguir o FMC." if p["hdg"] else ""), "ok")
            return
        texto = COMANDOS[p["comando"]][2]
        if d.get("chao") or (d.get("ap_algum") is False and not any(self._ligado(a) for a in self._aps)):
            self._terminar(f"{manobra.capitalize()} para {destino}: o piloto automático desligou, parei de acompanhar.", "meio")
        elif certo and (alt - p["alt"]) * lado >= AVANCO_FT:
            guardar_em = self._chave_guardar()
            if (not p["hdg"] and (p["teste"] or not self.airbus)
                    and self._guardados.get(guardar_em) != p["comando"]):
                self._guardados[guardar_em] = p["comando"]
                self._guardar()
            self._terminar(f"{manobra.capitalize()} iniciada para {destino}."
                           + (f" Funciona neste avião: {texto}." if p["teste"] else
                              f" Modo {texto.split('(')[1][:-1].split('/')[lado < 0]}." if self.airbus and "(" in texto else "")
                           + (" Em HDG não há CLB/DES: ponha em NAV para seguir o FMC." if p["hdg"] else ""), "ok")
        elif voo >= RESPOSTA_S and real >= RESPOSTA_MIN_REAL_S:
            print(f"subida_descida: {p['comando']} sem resposta, alt={alt:.0f} vs={vs:.0f}", flush=True)
            if vs * lado <= -VS_ANDANDO:
                self._terminar(f"ATENÇÃO: o avião está indo para o lado errado depois de {texto}. "
                               "Confira a potência e o modo do piloto automático.", "ruim")
            elif p["comando"] == "apertar" and self._ligado(self._gerenciado):
                # segue o FMC: trocar para OP CLB/OP DES passaria por cima de uma restrição
                self._terminar(f"ATENÇÃO: o avião está no modo gerenciado, mas não iniciou a {manobra} para {destino}. "
                               "Pode ser uma restrição de altitude no FMC. Confira no PFD.", "ruim")
            elif p["fila"]:
                p["anterior"], p["comando"] = p["comando"], None    # próximo candidato, com as mesmas conferências
            elif p["teste"]:
                self._terminar("Teste: nenhum comando iniciou a manobra neste avião. Inicie à mão "
                               "e me mande o flightbag.log.", "ruim")
            else:
                self._terminar(f"ATENÇÃO: o avião não iniciou a {manobra} para {destino}. Inicie à mão "
                               "e use Testar na tela Rota.", "ruim")
