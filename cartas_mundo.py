"""Cartas de aeródromo de vários países, sempre das fontes oficiais e gratuitas.

- CartasMundo: escolhe a fonte pelo código ICAO e responde no mesmo formato da
  CartasAisweb (dados_decea.py), que continua cuidando do Brasil:
    . EUA e territórios: FAA (d-TPP). Um índice por ciclo, baixado em segundo plano.
    . Espanha: ENAIRE (índice único do AIP).
    . Países com eAIP no formato padrão da Eurocontrol: uma página por aeródromo (EAIPS).
  País sem fonte aberta -> erro "sem_fonte" com links para o tablet abrir.

Só usa a biblioteca padrão. As cartas são do mundo real: podem diferir do simulador.
"""
import datetime
import hashlib
import html
from html.parser import HTMLParser
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

PASTA = os.path.dirname(os.path.abspath(__file__))
CICLO_BASE = datetime.date(2026, 1, 22)          # início do ciclo AIRAC 2601; um novo a cada 28 dias
LIMITE_PDF = 80 * 1024 * 1024                    # bytes: nenhuma carta chega perto disso
LISTA_VALE_S = 6 * 3600                          # segundos que a lista de um aeródromo fica na memória

NOMES_TIPO = {
    "ADC": "Aeródromo", "PDC": "Estacionamento", "GMC": "Movimento no solo", "SID": "Saídas (SID)",
    "STAR": "Chegadas (STAR)", "IAC": "Aproximação (IAC)", "VAC": "Aproximação visual", "ARC": "Área",
    "MRC": "Altitude mínima radar", "MIN": "Mínimos", "AOC": "Obstáculos", "PATC": "Terreno", "OUT": "Outras",
}
ORDEM = {t: i for i, t in enumerate(NOMES_TIPO)}


def _abrir(url, tempo=60):
    """(bytes, endereço final depois dos redirecionamentos)."""
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/?&=%#+,;@()~!$'*"),
                                 headers={"User-Agent": "Mozilla/5.0 (compatible; PilotoAuxiliarMSFS/1.0)"})
    with urllib.request.urlopen(req, timeout=tempo) as r:
        dados = r.read(LIMITE_PDF + 1)
        if len(dados) > LIMITE_PDF:
            raise RuntimeError("arquivo grande demais")
        return dados, r.geturl()


def _hoje():
    return datetime.datetime.now(datetime.timezone.utc).date()


def ciclo_airac(dia=None, voltar=0):
    """(número AAnn, data de início) do ciclo AIRAC em vigor; voltar=1 é o anterior."""
    dia = dia or _hoje()
    n = (dia - CICLO_BASE).days // 28 - voltar
    inicio = CICLO_BASE + datetime.timedelta(days=28 * n)
    ordem = (inicio.timetuple().tm_yday - 1) // 28 + 1
    return f"{inicio.year % 100:02d}{ordem:02d}", inicio


# ======================= Tipo da carta pelo título =======================
_REGRAS = (
    ("PATC", r"PRECISION APPROACH TERRAIN|\bPATC\b"),
    ("AOC", r"OBSTACLE|OBSTACULO|\bAOC\b|\bAOCA\b"),
    ("MRC", r"MINIMUM (RADAR |VECTORING |SURVEILLANCE )*ALTITUDE|SURVEILLANCE|\bATCSMAC\b|\bMVA\b|\bAMSR\b|\bMRC\b|RADAR"),
    ("PDC", r"PARKING|DOCKING|APRON|STAND\b|\bPDC\b|\bAPDC\b|ESTACIONAMI|STATIONNEMENT"),
    ("GMC", r"GROUND MOVEMENT|TAXI|\bGMC\b|MOUVEMENTS? A LA SURFACE|MOVIMIENTO"),
    ("STAR", r"\bSTARS?\b|ARRIVAL|ARRIVEE|LLEGADA"),
    ("SID", r"\bSIDS?\b|DEPARTURE|DEPART\b|SALIDA"),
    ("VAC", r"VISUAL (APPROACH|OPERATION|ARRIVAL)|\bVAC\b|\bVFR\b|\bVLC\b|LANDING CHART|APPROCHE A VUE"),
    ("IAC", r"INSTRUMENT APPROACH|\bIAC\b|\bILS\b|\bLOC\b|\bRNP\b|\bRNAV\b|\bVOR\b|\bNDB\b|\bGLS\b|\bMLS\b|\bTACAN\b|\bFNA\b|APPROACH"),
    ("ARC", r"\bAREA CHART\b|\bARC\b|\bCTR\b|\bTMA\b|REGIONAL"),
    ("ADC", r"AERODROME|AIRPORT|HELIPORT|\bADC?\b"),
)
_REGRAS = tuple((t, re.compile(r)) for t, r in _REGRAS)


def _sem_acento(texto):
    import unicodedata
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().upper()


def tipo_da_carta(titulo, arquivo=""):
    """Sigla do tipo (ADC, SID, IAC…) pelo título; sem pista no título, pelo nome do arquivo."""
    for texto in (titulo, arquivo):
        # "AD 2.EGLL-2-1" e "LE_AD_2_" são numeração do AIP, não "carta de aeródromo"
        limpo = re.sub(r"\bAD[ .]?2\b", " ", re.sub(r"[_\-./]+", " ", _sem_acento(texto or "")))
        for tipo, regra in _REGRAS:
            if regra.search(limpo):
                return tipo
    return "OUT"


# ======================= Links de PDF de uma página do AIP =======================
class _LinksPdf(HTMLParser):
    """Anota cada link de PDF com o texto do link, o da mesma linha da tabela e o da linha anterior."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []              # {href, texto, linha, antes}
        self._a = None               # link aberto
        self._linha = []             # textos soltos desde o começo da linha
        self._pendentes = []         # links da linha em andamento
        self._antes = ""             # última linha que só tinha texto
        self._ignorar = 0

    def _fechar_linha(self):
        texto = " ".join(" ".join(self._linha).split())
        if self._pendentes:
            for k in self._pendentes:
                k["linha"] = texto
            # título e link em linhas separadas: o título vale só para os links logo abaixo
        elif texto:
            self._antes = texto
        self._linha, self._pendentes = [], []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._ignorar += 1
        elif tag in ("tr", "h1", "h2", "h3", "h4", "h5", "h6", "table"):
            self._fechar_linha()
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if re.search(r"\.pdf($|[?#])", href, re.I):
                self._a = {"href": href, "texto": "", "linha": "", "antes": self._antes}
                self.links.append(self._a)
                self._pendentes.append(self._a)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._ignorar = max(0, self._ignorar - 1)
        elif tag == "a":
            self._a = None
        elif tag in ("tr", "table", "h1", "h2", "h3", "h4", "h5", "h6"):
            self._fechar_linha()

    def handle_data(self, dados):
        if self._ignorar or not dados.strip():
            return
        if self._a is not None:
            self._a["texto"] = " ".join((self._a["texto"] + " " + dados).split())
        else:
            self._linha.append(dados.strip())


def _links_pdf(pagina):
    p = _LinksPdf()
    p.feed(pagina)
    p.close()
    p._fechar_linha()
    return p.links


def _descritivo(texto):
    """O texto serve de título? (numeração como "AD 2.EGLL-2-1" ou "PDF" não serve)"""
    resto = re.sub(r"\b(AD|PDF|PAGE|CHART|CARTE)\b|\b[A-Z]{4}\b|[\d\W_]+", " ", _sem_acento(texto or ""))
    return len(resto.replace(" ", "")) >= 3


def _titulo(link, icao):
    arquivo = urllib.parse.unquote(link["href"].split("?")[0].split("#")[0].rsplit("/", 1)[-1])[:-4]
    nome_arquivo = re.sub(r"^[A-Z]{2}[ _]AD[ _]2[ _.]|^AD[ _]2[ _.]", "", arquivo.replace("_", " "))
    nome_arquivo = re.sub(rf"^{icao}\W*", "", nome_arquivo).strip()
    for t in (link["texto"], link["linha"], link["antes"], nome_arquivo):
        if _descritivo(t) and len(t) <= 160:
            return t, arquivo
    return (link["texto"] or nome_arquivo or arquivo), arquivo


def cartas_da_pagina(pagina, endereco, icao, filtro=None):
    """Cartas do aeródromo numa página HTML do AIP: [{tipo, nome, link}]."""
    cartas, vistos = [], set()
    for k in _links_pdf(pagina):
        link = urllib.parse.urljoin(endereco, html.unescape(k["href"].strip()).replace("\\", "/"))
        if link in vistos or urllib.parse.urlsplit(link).scheme not in ("http", "https"):
            continue
        if filtro and not filtro(link):
            continue
        nome, arquivo = _titulo(k, icao)
        if re.fullmatch(rf"[A-Z]{{2}}[-_ ]AD[-_ ]2[-_ .]{icao}([-_][a-z]{{2}}([-_][A-Z]{{2}})?)?", arquivo):
            continue                                       # o texto do AIP inteiro em PDF, não é carta
        vistos.add(link)
        cartas.append({"tipo": tipo_da_carta(nome, arquivo), "nome": nome, "link": link})
    return cartas


# ======================= eAIP no formato da Eurocontrol =======================
# {d} = data da edição (AAAA-MM-DD); {icao} = aeródromo. Sem {d}: endereço fixo, sempre o atual.
# "datas": página que lista as edições, para países que não publicam exatamente no ciclo AIRAC.
EAIPS = (
    {"pais": "Portugal", "fonte": "NAV Portugal", "prefixos": ("LP",),
     "pagina": "https://ais.nav.pt/wp-content/uploads/AIS_Files/eAIP_Current/eAIP_Online/eAIP/html/eAIP/"
               "LP-AD-2.{icao}-en-PT.html"},
    {"pais": "França", "fonte": "SIA", "prefixos": ("LF",),
     "pagina": "https://www.sia.aviation-civile.gouv.fr/media/dvd/eAIP_{d_fr}/FRANCE/AIRAC-{d}/html/eAIP/"
               "FR-AD-2.{icao}-fr-FR.html"},
    {"pais": "Reino Unido", "fonte": "NATS", "prefixos": ("EG",),
     "pagina": "https://www.aurora.nats.co.uk/htmlAIP/Publications/{d}-AIRAC/html/eAIP/EG-AD-2.{icao}-en-GB.html"},
    {"pais": "Holanda", "fonte": "LVNL", "prefixos": ("EH",), "datas": "https://eaip.lvnl.nl/",
     "pagina": "https://eaip.lvnl.nl/web/{d}-AIRAC/html/eAIP/EH-AD-2.{icao}-en-GB.html"},
    {"pais": "Bélgica e Luxemburgo", "fonte": "skeyes", "prefixos": ("EB", "EL"),
     "pagina": "https://ops.skeyes.be/html/belgocontrol_static/eaip/eAIP_Main/html/eAIP/EB-AD-2.{icao}-en-GB.html"},
    {"pais": "República Tcheca", "fonte": "ANS CR", "prefixos": ("LK",),
     "pagina": "https://aim.rlp.cz/eaip/html/eAIP/LK-AD-2.{icao}-en-GB.html"},
    {"pais": "Hungria", "fonte": "HungaroControl", "prefixos": ("LH",),
     "pagina": "https://ais-en.hungarocontrol.hu/aip/{d}/{d}-AIRAC/html/eAIP/LH-AD-2.{icao}-en-HU.html"},
    {"pais": "Noruega", "fonte": "Avinor", "prefixos": ("EN",), "datas": "https://aim-prod.avinor.no/no/AIP/",
     "pagina": "{base}/{d}-AIRAC/html/eAIP/EN-AD-2.{icao}-en-GB.html"},
    {"pais": "Eslovênia", "fonte": "Slovenia Control", "prefixos": ("LJ",),
     "pagina": "https://aim.sloveniacontrol.si/aim/eAIP/Operations/{d}-AIRAC/html/eAIP/LJ-AD-2.{icao}-en-GB.html"},
    {"pais": "Estônia", "fonte": "EANS", "prefixos": ("EE",),
     "pagina": "https://eaip.eans.ee/{d}/html/eAIP/EE-AD-2.{icao}-en-GB.html"},
)
MESES = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

# Países sem lista aberta que o programa consiga ler: o tablet oferece o site oficial.
SITES_OFICIAIS = (
    (("ED", "ET"), "Alemanha", "https://aip.dfs.de/basicIFR/"),
    (("LO",), "Áustria", "https://eaip.austrocontrol.at/"),
    (("NZ",), "Nova Zelândia", "https://www.aip.net.nz/"),
    (("WM", "WB"), "Malásia", "https://aip.caam.gov.my/"),
)
CHARTFOX = "https://chartfox.org/"


class FonteEaip:
    def __init__(self, cfg):
        self.cfg = cfg
        self.pais, self.fonte = cfg["pais"], cfg["fonte"]
        self._edicoes = None            # (hora, [(base, data)])

    def atende(self, icao):
        return icao.startswith(self.cfg["prefixos"])

    def _datas(self):
        """Edições a tentar, da mais nova em vigor para a mais antiga: [(base, 'AAAA-MM-DD')]."""
        if "{d}" not in self.cfg["pagina"]:
            return [("", "")]
        if self._edicoes and time.time() - self._edicoes[0] < LISTA_VALE_S:
            return self._edicoes[1]
        datas, base = [], ""
        if self.cfg.get("datas"):
            try:
                dados, final = _abrir(self.cfg["datas"], 30)
                base = (re.match(r"^(.*?/View/Index/\d+)", final) or [final.rstrip("/")])[0]
                hoje = _hoje().isoformat()
                datas = sorted({d for d in re.findall(r"(\d{4}-\d{2}-\d{2})-(?:NON-)?AIRAC",
                                                      dados.decode("utf-8", "replace")) if d <= hoje}, reverse=True)
            except Exception:
                pass                    # segue pelo calendário
        datas += [d for d in (ciclo_airac(voltar=v)[1].isoformat() for v in range(3)) if d not in datas]
        edicoes = [(base, d) for d in datas[:4]]
        self._edicoes = (time.time(), edicoes)
        return edicoes

    def listar(self, icao):
        """(cartas, edição). LookupError se o aeródromo não está no AIP."""
        nao_achou = None
        for base, d in self._datas():
            fr = f"{d[8:10]}_{MESES[int(d[5:7]) - 1]}_{d[:4]}" if d else ""
            url = self.cfg["pagina"].format(icao=icao, d=d, d_fr=fr, base=base)
            try:
                dados, final = _abrir(url, 60)
            except urllib.error.HTTPError as ex:
                if ex.code not in (403, 404, 410):
                    raise
                nao_achou = ex
                continue
            return cartas_da_pagina(dados.decode("utf-8", "replace"), final, icao), d
        raise LookupError("aeródromo não encontrado") from nao_achou


# ======================= Espanha (ENAIRE) =======================
class FonteEspanha:
    pais, fonte = "Espanha", "ENAIRE"
    INDICE = "https://aip.enaire.es/AIP/AIP-en.html"

    def __init__(self):
        self._pagina = None             # (hora, html, endereço)

    def atende(self, icao):
        return icao.startswith(("LE", "GC", "GE"))

    def listar(self, icao):
        if not self._pagina or time.time() - self._pagina[0] > LISTA_VALE_S:
            dados, final = _abrir(self.INDICE, 60)
            self._pagina = (time.time(), dados.decode("utf-8", "replace"), final)
        _, pagina, final = self._pagina
        cartas = cartas_da_pagina(pagina, final, icao, lambda u: f"/AD2/{icao}/" in u.upper())
        if not cartas:
            raise LookupError("aeródromo não encontrado")
        for c in cartas:                # aqui o nome do arquivo diz o tipo: LE_AD_2_LEBL_IAC_1_en.pdf
            m = re.search(rf"AD_2_{icao}_([A-Z]+)", c["link"])
            if m:
                c["tipo"] = {"PDCP": "PDC", "APDC": "PDC", "MVA": "MRC", "AMSR": "MRC"}.get(m[1], m[1])
                if c["tipo"] not in NOMES_TIPO:
                    c["tipo"] = tipo_da_carta(c["nome"])
        return cartas, ""


# ======================= EUA (FAA d-TPP) =======================
class FonteFaa:
    pais, fonte = "Estados Unidos", "FAA"
    SITE = "https://aeronav.faa.gov"
    TIPOS = {"IAP": "IAC", "APD": "ADC", "DP": "SID", "ODP": "SID", "STAR": "STAR", "MIN": "MIN",
             "HOT": "GMC", "LAH": "MIN", "DAU": "STAR"}

    def __init__(self, pasta=None):
        self.arquivo = os.path.join(pasta or os.path.join(PASTA, "dados_aeroportos"), "cartas_eua.json")
        self.indice = None              # {"ciclo": "2613", "aeroportos": {"KJFK": [[codigo, nome, pdf], …]}}
        self.estado = ""
        self.erro = None
        self._trava = threading.Lock()
        self._baixando = False
        self._tentou = 0.0

    def atende(self, icao):
        return icao.startswith(("K", "P", "TJ", "TI")) or len(icao) == 3

    def _enderecos(self):
        ciclo, inicio = ciclo_airac()
        return (f"{self.SITE}/d-tpp/{ciclo}/xml_data/d-tpp_Metafile.xml",
                "https://nfdc.faa.gov/webContent/dtpp/current.xml",
                f"{self.SITE}/upload_313-d/terminal/DDTPPE_{inicio:%y%m%d}.zip")

    @staticmethod
    def interpretar(arquivo):
        """XML d-TPP (arquivo aberto em binário) -> índice por aeroporto."""
        ciclo, aeroportos = "", {}
        for evento, el in ET.iterparse(arquivo, events=("start", "end")):
            if evento == "start":
                if el.tag == "digital_tpp":
                    ciclo = el.get("cycle", "")
            elif el.tag == "airport_name":
                cartas = []
                for r in el.iter("record"):
                    pdf = (r.findtext("pdf_name") or "").strip()
                    if re.fullmatch(r"[\w\-]+\.pdf", pdf, re.I) and (r.findtext("useraction") or "").strip() != "D":
                        cartas.append([(r.findtext("chart_code") or "").strip(),
                                       (r.findtext("chart_name") or "").strip(), pdf])
                for codigo in {el.get("icao_ident", "").strip(), el.get("apt_ident", "").strip()} - {""}:
                    aeroportos[codigo] = cartas
                el.clear()
        if not re.fullmatch(r"\d{4}", ciclo) or not aeroportos:
            raise ValueError("índice da FAA em formato inesperado")
        return {"ciclo": ciclo, "aeroportos": aeroportos}

    def _baixar_indice(self):
        erro = None
        for url in self._enderecos():
            try:
                dados, _ = _abrir(url, 180)
                if dados[:2] == b"PK":
                    with zipfile.ZipFile(io.BytesIO(dados)) as z:
                        nomes = [i for i in z.infolist() if i.filename.lower().endswith(".xml")]
                        nome = next((i for i in nomes if "metafile" in i.filename.lower()), None) \
                            or max(nomes, key=lambda i: i.file_size)
                        with z.open(nome) as f:
                            return self.interpretar(f)
                return self.interpretar(io.BytesIO(dados))
            except Exception as ex:
                erro = erro or ex
        raise RuntimeError(f"a FAA não respondeu ({erro})")

    def _trabalhar(self):
        try:
            novo = self._baixar_indice()
            os.makedirs(os.path.dirname(self.arquivo), exist_ok=True)
            with open(self.arquivo + ".tmp", "w", encoding="utf-8") as f:
                json.dump(novo, f, separators=(",", ":"))
            os.replace(self.arquivo + ".tmp", self.arquivo)
            self.indice, self.erro = novo, None
        except Exception as ex:
            self.erro = str(ex)
        finally:
            self._tentou = time.time()
            self._baixando = False

    def preparar(self):
        """Carrega o índice do disco e, se é de outro ciclo, começa a baixar o novo. Não espera."""
        with self._trava:
            if self.indice is None:
                try:
                    with open(self.arquivo, encoding="utf-8") as f:
                        self.indice = json.load(f)
                except (OSError, ValueError):
                    pass
            vencido = not self.indice or self.indice["ciclo"] < ciclo_airac()[0]
            # depois de uma falha, espera 1 minuto antes de insistir
            if vencido and not self._baixando and time.time() - self._tentou > 60:
                self._baixando, self.erro = True, None
                threading.Thread(target=self._trabalhar, daemon=True).start()

    def listar(self, icao):
        self.preparar()
        if not self.indice:
            if self._baixando:
                raise BlockingIOError("Baixando o índice de cartas da FAA (só na primeira vez em cada ciclo)…")
            raise RuntimeError(self.erro or "índice da FAA indisponível")
        cartas = self.indice["aeroportos"].get(icao)
        if cartas is None:
            raise LookupError("aeródromo não encontrado")
        ciclo = self.indice["ciclo"]
        return [{"tipo": self.TIPOS.get(cod) or tipo_da_carta(nome), "nome": nome,
                 "link": f"{self.SITE}/d-tpp/{ciclo}/{pdf}"} for cod, nome, pdf in cartas], ciclo


# ======================= Todas as fontes juntas =======================
class CartasMundo:
    """Mesma interface da CartasAisweb (listar, pdf, limpar_antigas), para qualquer país."""

    def __init__(self, aisweb, pasta=None):
        self.aisweb = aisweb
        self.pasta = pasta or aisweb.pasta
        self.fontes = [FonteFaa(os.path.dirname(self.pasta)), FonteEspanha()] + [FonteEaip(c) for c in EAIPS]
        self._listas = {}               # icao -> (hora, resultado)
        self._links = {}                # id -> link do PDF

    def paises(self):
        return ["Brasil"] + [f.pais for f in self.fontes]

    def limpar_antigas(self):
        return self.aisweb.limpar_antigas()          # mesma pasta de PDFs

    @staticmethod
    def _brasil(icao):
        return len(icao) == 4 and icao[0] == "S" and icao[1] in "BDIJNSW"

    def _sem_fonte(self, icao, fonte=None):
        nome, links = "", []
        for prefixos, pais, url in SITES_OFICIAIS:
            if icao.startswith(prefixos):
                nome = pais
                links.append({"nome": f"Site oficial ({pais})", "url": url})
        links.append({"nome": "ChartFox", "url": CHARTFOX + icao})
        return {"icao": icao, "erro": "sem_fonte", "pais": fonte.pais if fonte else nome, "cartas": [], "links": links}

    def listar(self, icao):
        icao = re.sub(r"[^A-Z0-9]", "", (icao or "").upper())[:4]
        if self._brasil(icao):
            return dict(self.aisweb.listar(icao), pais="Brasil", fonte="DECEA / AISWEB")
        if len(icao) < 3:
            return {"icao": icao, "erro": "Informe um código ICAO de 4 letras.", "cartas": []}
        fonte = next((f for f in self.fontes if f.atende(icao)), None)
        if not fonte:
            return self._sem_fonte(icao)
        guardado = self._listas.get(icao)
        if guardado and time.time() - guardado[0] < LISTA_VALE_S:
            return guardado[1]
        resposta = {"icao": icao, "erro": None, "cartas": [], "pais": fonte.pais, "fonte": fonte.fonte}
        try:
            cartas, edicao = fonte.listar(icao)
        except BlockingIOError as ex:
            return dict(resposta, aguarde=str(ex))
        except LookupError as ex:
            print(f"Cartas {icao} ({fonte.fonte}): não encontrado ({ex.__cause__ or ex})")
            return dict(self._sem_fonte(icao, fonte), erro=f"{icao} não está nas cartas publicadas ({fonte.fonte}).")
        except Exception as ex:
            print(f"Cartas {icao} ({fonte.fonte}): {type(ex).__name__}: {ex}")
            return dict(self._sem_fonte(icao, fonte), erro=f"Não consegui ler as cartas ({fonte.fonte}): {ex}")
        print(f"Cartas {icao} ({fonte.fonte}): {len(cartas)} cartas, edição {edicao or 'atual'}")
        publico = []
        for i, c in enumerate(cartas):
            # o ciclo entra no id: o mesmo endereço muda de conteúdo a cada ciclo
            ident = "m" + hashlib.sha1(f"{ciclo_airac()[0]} {c['link']}".encode()).hexdigest()[:20]
            self._links[ident] = c["link"]
            publico.append((ORDEM.get(c["tipo"], 99), i,
                            {"id": ident, "tipo": c["tipo"], "tipo_nome": NOMES_TIPO.get(c["tipo"], c["tipo"]),
                             "nome": c["nome"], "data": ""}))
        resposta["cartas"] = [c for _, _, c in sorted(publico, key=lambda x: x[:2])]
        resposta["edicao"] = edicao
        if not publico:
            return dict(self._sem_fonte(icao, fonte), erro=f"Nenhuma carta publicada para {icao} ({fonte.fonte}).")
        if len(self._listas) > 30:
            self._listas.pop(next(iter(self._listas)))
        self._listas[icao] = (time.time(), resposta)
        return resposta

    def pdf(self, ident):
        """Bytes do PDF da carta (baixado uma vez por ciclo e guardado em disco)."""
        ident = re.sub(r"[^A-Za-z0-9_-]", "", ident or "")
        if not re.fullmatch(r"m[0-9a-f]{20}", ident):
            return self.aisweb.pdf(ident)
        caminho = os.path.join(self.pasta, ident + ".pdf")
        if os.path.exists(caminho):
            with open(caminho, "rb") as f:
                return f.read()
        link = self._links.get(ident)
        if not link:
            raise FileNotFoundError("abra a lista de cartas do aeródromo de novo")
        dados, _ = _abrir(link, 90)
        if b"%PDF" not in dados[:1024]:
            raise RuntimeError("a fonte não devolveu um PDF")
        os.makedirs(self.pasta, exist_ok=True)
        with open(caminho + ".tmp", "wb") as f:
            f.write(dados)
        os.replace(caminho + ".tmp", caminho)
        return dados
