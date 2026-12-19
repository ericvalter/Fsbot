"""
Dados oficiais do DECEA (Brasil) para o tablet.

- EspacosAereos: TMA, CTR, ATZ, FIZ e áreas restritas/proibidas/perigosas,
  do GeoServer público do GEOAISWEB (não precisa de cadastro). Baixa uma vez
  e guarda em dados_aeroportos/espacos_aereos.json; renova a cada 28 dias
  (ciclo AIRAC).
- CartasAisweb: lista e baixa as cartas (ADC, SID, STAR, IAC, VAC…) de um
  aeródromo brasileiro pela API AISWEB. Essa API precisa de chave gratuita
  (API KEY + API PASS), pedida ao SAC do DECEA:
  https://aisweb.decea.mil.br/?i=publicacoes&p=api

Só usa a biblioteca padrão do Python.
"""

import base64
import json
import os
import sys
from array import array
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

PASTA = os.path.dirname(os.path.abspath(__file__))


def _baixar(url, tempo=90):
    req = urllib.request.Request(url, headers={"User-Agent": "PilotoAuxiliarMSFS/1.0"})
    with urllib.request.urlopen(req, timeout=tempo) as r:
        return r.read()


# ======================= Espaços aéreos =======================
GEOSERVER = "https://geoaisweb.decea.mil.br/geoserver/ows"
# camada do GeoServer -> tipo mostrado no tablet
CAMADAS_ESPACO = (("ICA:TMA", "TMA"), ("ICA:CTR", "CTR"), ("ICA:ATZ", "ATZ"), ("ICA:fiz", "FIZ"),
                  ("ICA:eac_r", "R"), ("ICA:eac_p", "P"), ("ICA:eac_d", "D"))
ORDEM_DESENHO = {"TMA": 0, "FIZ": 1, "CTR": 2, "ATZ": 3, "D": 4, "R": 5, "P": 6}


def _limite(valor, unidade, referencia=None):
    """Texto de um limite vertical: SFC, 3500 ft, FL195…"""
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "?"
    unidade = (unidade or "").upper()
    referencia = (referencia or "").upper()
    if v == 0 and unidade != "FL":
        return "SFC"
    if unidade == "FL" or referencia == "STD":
        return f"FL{int(round(v)):03d}"
    texto = f"{int(round(v))} ft"
    return texto + (" AGL" if referencia in ("SFC", "AGL") else "")


def _aneis(geometria):
    """Polígono/multipolígono GeoJSON -> lista de anéis externos [[lat, lon], …]."""
    if not geometria:
        return []
    tipo, coords = geometria.get("type"), geometria.get("coordinates") or []
    if tipo == "Polygon":
        poligonos = [coords]
    elif tipo == "MultiPolygon":
        poligonos = coords
    else:
        return []
    aneis = []
    for pol in poligonos:
        if not pol:
            continue
        anel = [(p[0], p[1]) for p in pol[0] if len(p) >= 2]
        if len(anel) < 3:
            continue
        # GeoJSON é lon,lat. Se vier invertido, a "latitude" ficaria fora do Brasil (< -40)
        if sum(p[1] for p in anel) / len(anel) < -40:
            anel = [(p[1], p[0]) for p in anel]
        aneis.append([[round(p[1], 4), round(p[0], 4)] for p in anel])
    return aneis


def converter_feicao(f, tipo):
    """Feição do GeoServer -> dicionário enxuto para o tablet (ou None)."""
    pr = f.get("properties") or {}
    aneis = _aneis(f.get("geometry"))
    if not aneis:
        return None
    if tipo in ("R", "P", "D"):
        ident = pr.get("id") or pr.get("designador") or ""
        nome = pr.get("nome") or ""
        superior = _limite(pr.get("upperlimit"), pr.get("uom_ulimit"))
        inferior = _limite(pr.get("lowerlimit"), pr.get("uom_llimit"))
        obs = pr.get("observacao")
    else:
        ident = pr.get("ident") or ""
        nome = pr.get("nam") or ""
        # nomes dos campos do DECEA: uplimituni = unidade do teto; lowerlimit = unidade da base;
        # lowerlimi1 = valor da base; codedistve / codedistv1 = referência (STD, MSL, SFC)
        superior = _limite(pr.get("upperlimit"), pr.get("uplimituni"), pr.get("codedistve"))
        inferior = _limite(pr.get("lowerlimi1"), pr.get("lowerlimit"), pr.get("codedistv1"))
        obs = pr.get("txtrmk_loc")
    lats = [p[0] for a in aneis for p in a]
    lons = [p[1] for a in aneis for p in a]
    return {"tipo": tipo, "ident": ident, "nome": str(nome).strip(),
            "inferior": inferior, "superior": superior, "obs": obs,
            "fir": pr.get("relatedfir") or pr.get("fir"),
            "caixa": [min(lats), min(lons), max(lats), max(lons)], "aneis": aneis}


def compactar(c, passo=0.0005):
    """Guarda os anéis como array de floats (lat, lon, lat, lon…), sem pontos a menos de
    ~50 m do anterior: usa ~20 vezes menos memória que listas de listas."""
    aneis = []
    for anel in c.get("aneis") or []:
        if isinstance(anel, str):                                    # formato 3: binário em base64
            plano = array("f")
            plano.frombytes(base64.b64decode(anel))
            if sys.byteorder == "big":
                plano.byteswap()
            if len(plano) >= 6:
                aneis.append(plano)
            continue
        if anel and not isinstance(anel[0], (list, tuple)):          # formato 2: lat, lon, lat…
            anel = [(anel[k], anel[k + 1]) for k in range(0, len(anel) - 1, 2)]
        plano = array("f")
        ult = None
        for i, (lat, lon) in enumerate(anel):
            ultimo_ponto = i == len(anel) - 1
            if ult and not ultimo_ponto and abs(lat - ult[0]) < passo and abs(lon - ult[1]) < passo:
                continue
            plano.extend((lat, lon))
            ult = (lat, lon)
        if len(plano) >= 6:
            aneis.append(plano)
    return dict(c, aneis=aneis)


class EspacosAereos:
    def __init__(self, pasta=None, dias_validade=28):
        self.pasta = pasta or os.path.join(PASTA, "dados_aeroportos")
        self.arquivo = os.path.join(self.pasta, "espacos_aereos.json")
        self.dias_validade = dias_validade
        self.estado = "não carregado"
        self.erro = None
        self.feicoes = []

    def carregar_em_segundo_plano(self):
        threading.Thread(target=self.carregar, daemon=True).start()

    def _baixar_tudo(self):
        feicoes, erros = [], []
        for camada, tipo in CAMADAS_ESPACO:
            self.estado = f"baixando {tipo}…"
            url = GEOSERVER + "?" + urllib.parse.urlencode({
                "service": "WFS", "version": "1.0.0", "request": "GetFeature",
                "typeName": camada, "outputFormat": "application/json"})
            try:
                dados = json.loads(_baixar(url))
                for f in dados.get("features") or []:
                    c = converter_feicao(f, tipo)
                    if c:
                        feicoes.append(c)
            except Exception as ex:
                erros.append(f"{tipo}: {ex}")
        if not feicoes:
            raise RuntimeError("; ".join(erros) or "nenhum espaço aéreo recebido")
        self._gravar(feicoes, erros)

    def _gravar(self, feicoes, erros=None):
        """Grava as áreas com anéis achatados (lat, lon, lat, lon…): o arquivo carrega com
        muito menos memória temporária."""
        def binario(a):
            plano = a if isinstance(a, array) else array("f", [v for p in a for v in p])
            if sys.byteorder == "big":
                plano = array("f", plano)
                plano.byteswap()
            return base64.b64encode(plano.tobytes()).decode("ascii")
        leves = [dict(c, aneis=[binario(a) for a in c["aneis"]]) for c in feicoes]
        os.makedirs(self.pasta, exist_ok=True)
        with open(self.arquivo + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"baixado": time.time(), "formato": 3, "erros": erros or [], "feicoes": leves},
                      f, ensure_ascii=False, separators=(",", ":"))
        os.replace(self.arquivo + ".tmp", self.arquivo)

    def carregar(self):
        try:
            velho = (not os.path.exists(self.arquivo) or
                     time.time() - os.path.getmtime(self.arquivo) > self.dias_validade * 86400)
            if velho:
                try:
                    self._baixar_tudo()
                except Exception as ex:
                    if not os.path.exists(self.arquivo):     # sem cópia antiga: desiste
                        raise
                    self.erro = f"usando cópia antiga ({ex})"
            with open(self.arquivo, encoding="utf-8") as f:
                dados = json.load(f)
            brutas = dados.get("feicoes") or []
            antigo = dados.get("formato") != 3
            feicoes = []
            while brutas:                               # converte e libera uma área por vez
                feicoes.append(compactar(brutas.pop()))
            del dados, brutas
            if antigo:                                  # arquivo antigo: regrava no formato leve,
                mtime = os.path.getmtime(self.arquivo)  # mantendo a data (validade de 28 dias)
                self._gravar(feicoes)
                os.utime(self.arquivo, (mtime, mtime))
            feicoes.sort(key=lambda c: ORDEM_DESENHO.get(c["tipo"], 9))
            self.feicoes = feicoes
            self.estado = "pronto"
        except Exception as ex:
            self.estado = "erro"
            self.erro = str(ex)

    def na_area(self, sul, oeste, norte, leste, tipos=None):
        saida = []
        for c in self.feicoes:
            s, o, n, l = c["caixa"]
            if n < sul or s > norte or l < oeste or o > leste:
                continue
            if tipos and c["tipo"] not in tipos:
                continue
            saida.append(dict(c, aneis=[[[round(a[k], 4), round(a[k + 1], 4)] for k in range(0, len(a), 2)]
                                        for a in c["aneis"]]))
        return saida


# ======================= Cartas (API AISWEB) =======================
APIS_AISWEB = ("https://api.decea.mil.br/aisweb/", "https://aisweb.decea.mil.br/api/")
NOMES_TIPO_CARTA = {
    "ADC": "Aeródromo", "PDC": "Estacionamento", "GMC": "Movimento no solo",
    "AOC": "Obstáculos", "SID": "Saídas (SID)", "STAR": "Chegadas (STAR)",
    "IAC": "Aproximação (IAC)", "VAC": "Aproximação visual", "ARC": "Área",
    "PATC": "Terreno", "MRC": "Altitude mínima radar", "ENRC": "Em rota",
}
ORDEM_TIPOS = ["ADC", "PDC", "GMC", "SID", "STAR", "IAC", "VAC", "ARC", "AOC", "PATC", "MRC"]


class CartasAisweb:
    def __init__(self, pasta=None):
        self.pasta = pasta or os.path.join(PASTA, "dados_aeroportos", "cartas")
        self.chave, self.senha = "", ""
        self._listas = {}          # icao -> (hora, resultado)
        self._links = {}           # id -> link do PDF

    def limpar_antigas(self, dias=60):
        """Apaga PDFs de cartas não abertos há mais de 'dias' (o cache no disco não cresce sem fim)."""
        apagadas = 0
        try:
            for nome in os.listdir(self.pasta):
                c = os.path.join(self.pasta, nome)
                if nome.lower().endswith((".pdf", ".tmp")) and time.time() - os.path.getatime(c) > dias * 86400:
                    os.remove(c)
                    apagadas += 1
        except OSError:
            pass
        return apagadas

    def configurada(self):
        return bool(self.chave and self.senha)

    def _consultar(self, icao):
        ultimo = None
        for base in APIS_AISWEB:
            url = base + "?" + urllib.parse.urlencode({
                "apiKey": self.chave, "apiPass": self.senha, "area": "cartas", "IcaoCode": icao})
            try:
                texto = _baixar(url, 30).decode("utf-8", "replace")
                if "chave válida" in texto or "parametros obrigat" in texto.lower():
                    raise PermissionError("chave/senha da AISWEB recusadas")
                return texto
            except PermissionError:
                raise
            except Exception as ex:
                ultimo = ex
        raise RuntimeError(f"AISWEB fora do ar ({ultimo})")

    @staticmethod
    def interpretar(texto):
        """XML da AISWEB -> lista de cartas."""
        raiz = ET.fromstring(texto.encode("utf-8") if isinstance(texto, str) else texto)
        cartas = []
        for item in raiz.iter("item"):
            def campo(nome):
                el = item.find(nome)
                return (el.text or "").strip() if el is not None and el.text else ""
            link = campo("link")
            if not link:
                continue
            tipo = campo("tipo").upper()
            cartas.append({"id": campo("id") or str(len(cartas)), "tipo": tipo,
                           "tipo_nome": campo("tipo_descr") or NOMES_TIPO_CARTA.get(tipo, tipo),
                           "nome": campo("nome"), "data": campo("dt"), "emenda": campo("amdt"),
                           "link": link})
        ordem = {t: i for i, t in enumerate(ORDEM_TIPOS)}
        cartas.sort(key=lambda c: (ordem.get(c["tipo"], 99), c["nome"]))
        return cartas

    def listar(self, icao):
        icao = re.sub(r"[^A-Z0-9]", "", (icao or "").upper())[:4]
        if len(icao) != 4:
            return {"icao": icao, "erro": "Informe um código ICAO de 4 letras.", "cartas": []}
        if not icao.startswith("S"):
            return {"icao": icao, "erro": "A AISWEB só tem cartas de aeródromos brasileiros (SB…, SD…, SN…, SS…, SW…).",
                    "cartas": []}
        if not self.configurada():
            return {"icao": icao, "erro": "sem_chave", "cartas": []}
        guardado = self._listas.get(icao)
        if guardado and time.time() - guardado[0] < 6 * 3600:
            return guardado[1]
        try:
            cartas = self.interpretar(self._consultar(icao))
            for c in cartas:
                self._links[c["id"]] = c["link"]
            publico = [{k: v for k, v in c.items() if k != "link"} for c in cartas]
            res = {"icao": icao, "erro": None if cartas else "Nenhuma carta publicada para este aeródromo.",
                   "cartas": publico}
            if len(self._listas) > 30:
                self._listas.pop(next(iter(self._listas)))
            self._listas[icao] = (time.time(), res)
            return res
        except Exception as ex:
            return {"icao": icao, "erro": str(ex), "cartas": []}

    def pdf(self, ident):
        """Bytes do PDF da carta (guardado em disco; a AISWEB só é consultada na 1ª vez)."""
        ident = re.sub(r"[^A-Za-z0-9_-]", "", ident or "")
        if not ident:
            raise FileNotFoundError("carta inválida")
        caminho = os.path.join(self.pasta, ident + ".pdf")
        if os.path.exists(caminho) and time.time() - os.path.getmtime(caminho) < 28 * 86400:
            with open(caminho, "rb") as f:
                return f.read()
        link = self._links.get(ident)
        if not link:
            raise FileNotFoundError("abra a lista de cartas do aeródromo de novo")
        dados = _baixar(link, 60)
        if not dados.startswith(b"%PDF"):          # alguns links pedem a chave junto
            sep = "&" if "?" in link else "?"
            dados = _baixar(link + sep + urllib.parse.urlencode(
                {"apikey": self.chave, "apiPass": self.senha}), 60)
        if not dados.startswith(b"%PDF"):
            raise RuntimeError("a AISWEB não devolveu um PDF")
        os.makedirs(self.pasta, exist_ok=True)
        with open(caminho + ".tmp", "wb") as f:
            f.write(dados)
        os.replace(caminho + ".tmp", caminho)
        return dados
