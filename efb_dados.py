"""
Dados do Flight Bag (tablet) que não vêm prontos do SimConnect.

- BaseAeroportos: aeroportos, pistas e frequências do OurAirports (base pública),
  baixados uma vez e guardados na pasta dados_aeroportos/.
- Diario: diário de bordo automático (decolagem e pouso detectados pelo simulador).
- METAR/TAF: decodificação em português dos dados do aviationweather.gov.
- metar_do_aviao: METAR montado com o clima que o simulador informa no avião.

Só usa a biblioteca padrão do Python.
"""

import csv
import sys
import io
import json
import math
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone

PASTA = os.path.dirname(os.path.abspath(__file__))


def _baixar(url, tempo=60):
    req = urllib.request.Request(url, headers={"User-Agent": "PilotoAuxiliarMSFS/1.0"})
    with urllib.request.urlopen(req, timeout=tempo) as r:
        return r.read()


def distancia_nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(min(1.0, a)))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# =====================================================================
# Base de aeroportos (OurAirports)
# =====================================================================
ARQUIVOS_OURAIRPORTS = ("airports.csv", "runways.csv", "airport-frequencies.csv")
ARQUIVOS_OPCIONAIS = ("navaids.csv",)      # se não baixar, o resto funciona igual
FONTES_OURAIRPORTS = ("https://ourairports.com/data/",
                      "https://davidmegginson.github.io/ourairports-data/")
TIPOS_UTEIS = {"large_airport", "medium_airport", "small_airport", "seaplane_base"}
SUPERFICIES = {"ASP": "asfalto", "ASPH": "asfalto", "CON": "concreto", "CONC": "concreto",
               "GRS": "grama", "GRASS": "grama", "TURF": "grama", "GRE": "cascalho",
               "GRAVEL": "cascalho", "GVL": "cascalho", "DIRT": "terra", "SAND": "areia",
               "WATER": "água", "PEM": "asfalto", "BIT": "betume", "COP": "compactado"}
TIPOS_FREQ = {"TWR": "Torre", "GND": "Solo", "APP": "Aproximação", "DEP": "Saída",
              "ATIS": "ATIS", "CTAF": "CTAF", "UNIC": "Unicom", "UNICOM": "Unicom",
              "CLD": "Autorização", "DEL": "Autorização", "AFIS": "AFIS", "RDO": "Rádio",
              "ACC": "Controle", "CNTR": "Controle", "FSS": "Informação", "A/G": "Ar-solo"}


_CAMPOS_AP = ("ident", "icao", "iata", "nome", "tipo", "cidade", "pais", "lat", "lon", "elev_ft")
_CAMPOS_NAV = ("ident", "nome", "tipo", "lat", "lon", "freq", "unidade", "dme_canal", "aeroporto")


class _Aeroportos:
    """Código (ICAO, ident, GPS ou IATA) -> aeroporto. Guarda tuplas (leve) e entrega
    dicionários só para quem consulta, como um dict comum (get, [], in, len)."""

    def __init__(self, dados=None, indice=None):
        self.dados = dados or []          # lista de tuplas (_CAMPOS_AP)
        self.indice = indice or {}        # código -> posição em dados

    def _dict(self, i):
        return dict(zip(_CAMPOS_AP, self.dados[i]))

    def get(self, codigo, padrao=None):
        i = self.indice.get(codigo)
        return padrao if i is None else self._dict(i)

    def __getitem__(self, codigo):
        return self._dict(self.indice[codigo])

    def __contains__(self, codigo):
        return codigo in self.indice

    def __len__(self):
        return len(self.dados)


class BaseAeroportos:
    def __init__(self, pasta=None, dias_validade=60):
        self.pasta = pasta or os.path.join(PASTA, "dados_aeroportos")
        self.dias_validade = dias_validade
        self.estado = "não carregada"
        self.erro = None
        self.aeroportos = _Aeroportos()   # código -> dados (compacto)
        self._lats = []                   # latitudes em ordem (busca do mais próximo)
        self._ordem = []                  # posição em aeroportos.dados, na mesma ordem
        self.navaids = []                 # tuplas (_CAMPOS_NAV), em ordem de latitude
        self._cache = {}                  # pistas/frequências dos últimos aeroportos consultados
        self._trava = threading.Lock()

    # ---- carga ----
    def carregar_em_segundo_plano(self):
        threading.Thread(target=self.carregar, daemon=True).start()

    def _garantir_arquivos(self):
        os.makedirs(self.pasta, exist_ok=True)
        for nome in ARQUIVOS_OURAIRPORTS + ARQUIVOS_OPCIONAIS:
            caminho = os.path.join(self.pasta, nome)
            velho = (not os.path.exists(caminho) or
                     time.time() - os.path.getmtime(caminho) > self.dias_validade * 86400)
            if not velho:
                continue
            self.estado = f"baixando {nome}…"
            ultimo_erro = None
            for base in FONTES_OURAIRPORTS:
                try:
                    dados = _baixar(base + nome)
                    if len(dados) < 1000:
                        raise ValueError("arquivo vazio")
                    with open(caminho + ".tmp", "wb") as f:
                        f.write(dados)
                    os.replace(caminho + ".tmp", caminho)
                    ultimo_erro = None
                    break
                except Exception as ex:
                    ultimo_erro = ex
            if ultimo_erro and not os.path.exists(caminho) and nome not in ARQUIVOS_OPCIONAIS:
                raise RuntimeError(f"não consegui baixar {nome}: {ultimo_erro}")

    def carregar(self):
        try:
            self._garantir_arquivos()
            self.estado = "lendo…"
            intern = sys.intern
            dados, indice, iatas = [], {}, {}
            with open(os.path.join(self.pasta, "airports.csv"), encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    tipo = r.get("type")
                    if tipo not in TIPOS_UTEIS:            # sem fechados, heliportos e balões
                        continue
                    lat, lon = _num(r.get("latitude_deg")), _num(r.get("longitude_deg"))
                    if lat is None or lon is None:
                        continue
                    ident = r.get("ident")
                    dados.append((ident, r.get("icao_code") or r.get("gps_code") or ident,
                                  r.get("iata_code") or None, r.get("name"), intern(tipo),
                                  r.get("municipality") or None, intern(r.get("iso_country") or ""),
                                  round(lat, 5), round(lon, 5), _num(r.get("elevation_ft"))))
                    pos = len(dados) - 1
                    for codigo in {ident, r.get("icao_code"), r.get("gps_code")}:
                        if codigo:
                            indice.setdefault(codigo.upper(), pos)
                    if r.get("iata_code"):
                        iatas.setdefault(r["iata_code"].upper(), pos)
            for codigo, pos in iatas.items():              # GRU, SDU… (sem sobrepor ICAO)
                indice.setdefault(codigo, pos)
            ordem = sorted(range(len(dados)), key=lambda k: dados[k][7])
            navaids = []
            caminho_nav = os.path.join(self.pasta, "navaids.csv")
            if os.path.exists(caminho_nav):
                with open(caminho_nav, encoding="utf-8") as f:
                    for r in csv.DictReader(f):
                        lat, lon = _num(r.get("latitude_deg")), _num(r.get("longitude_deg"))
                        khz = _num(r.get("frequency_khz"))
                        tipo = (r.get("type") or "").upper()
                        if lat is None or lon is None or not tipo:
                            continue
                        eh_vhf = tipo in ("VOR", "VOR-DME", "VORTAC", "DME", "TACAN")
                        if eh_vhf and khz and khz > 10000:
                            freq, unidade = round(khz / 1000, 2), "MHz"     # 115300 kHz -> 115.30 MHz
                        elif eh_vhf and khz and 100 <= khz < 140:
                            freq, unidade = khz, "MHz"                      # já veio em MHz
                        else:
                            freq, unidade = khz, "kHz"                      # NDB
                        navaids.append((r.get("ident"), (r.get("name") or "").title(), intern(tipo),
                                        round(lat, 5), round(lon, 5), freq, intern(unidade),
                                        r.get("dme_channel") or None, r.get("associated_airport") or None))
            navaids.sort(key=lambda n: n[3])
            with self._trava:
                self.aeroportos = _Aeroportos(dados, indice)
                self._ordem = ordem
                self._lats = [dados[k][7] for k in ordem]
                self.navaids = navaids
                self._lats_nav = [n[3] for n in navaids]
                self._cache = {}
            self.estado = "pronta"
            self.erro = None
        except Exception as ex:
            self.estado = "erro"
            self.erro = str(ex)

    def _linhas_de(self, arquivo, ident):
        """Linhas do CSV de um aeroporto (pistas ou frequências), lidas só quando pedidas."""
        chave = (arquivo, ident)
        if chave in self._cache:
            return self._cache[chave]
        alvo1, alvo2 = f',"{ident}",', f",{ident},"
        saida = []
        try:
            with open(os.path.join(self.pasta, arquivo), encoding="utf-8") as f:
                cab = next(csv.reader([f.readline()]))
                for linha in f:
                    if alvo1 in linha or alvo2 in linha:      # filtro rápido antes do csv
                        r = dict(zip(cab, next(csv.reader([linha]))))
                        if (r.get("airport_ident") or "").upper() == ident:
                            saida.append(r)
        except OSError:
            pass
        if len(self._cache) > 40:
            self._cache.pop(next(iter(self._cache)))
        self._cache[chave] = saida
        return saida

    def _pistas(self, ident):
        pistas = []
        for r in self._linhas_de("runways.csv", ident):
            if r.get("closed") == "1":
                continue
            pistas.append({
                "le": r.get("le_ident"), "he": r.get("he_ident"),
                "comprimento_ft": _num(r.get("length_ft")), "largura_ft": _num(r.get("width_ft")),
                "superficie": r.get("surface") or "", "iluminada": r.get("lighted") == "1",
                "le_rumo": _num(r.get("le_heading_degT")), "he_rumo": _num(r.get("he_heading_degT")),
                "le_elev": _num(r.get("le_elevation_ft")), "he_elev": _num(r.get("he_elevation_ft"))})
        return pistas

    def _frequencias(self, ident):
        return [{"tipo": r.get("type") or "", "descricao": r.get("description") or "",
                 "mhz": _num(r.get("frequency_mhz"))}
                for r in self._linhas_de("airport-frequencies.csv", ident)]

    @property
    def pronta(self):
        return self.estado == "pronta"

    # ---- consultas ----
    def mais_proximo(self, lat, lon, max_nm=30):
        if not self.pronta or lat is None or lon is None:
            return None, None
        import bisect
        melhor, melhor_d = None, None
        janela = max_nm / 60.0 + 0.1
        dados = self.aeroportos.dados
        i0 = bisect.bisect_left(self._lats, lat - janela)
        i1 = bisect.bisect_right(self._lats, lat + janela)
        for k in self._ordem[i0:i1]:
            t = dados[k]
            d = distancia_nm(lat, lon, t[7], t[8])
            peso = d + (0 if t[4] in ("large_airport", "medium_airport") else 0.3)
            if d <= max_nm and (melhor_d is None or peso < melhor_d):
                melhor, melhor_d = k, peso
        if melhor is None:
            return None, None
        a = self.aeroportos._dict(melhor)
        return a, distancia_nm(lat, lon, a["lat"], a["lon"])

    def navaids_na_area(self, sul, oeste, norte, leste, limite=400):
        """VOR/NDB dentro do retângulo (graus). Lista ordenada por latitude: busca binária."""
        if not self.pronta or not self.navaids:
            return []
        import bisect
        lats = getattr(self, "_lats_nav", None)
        if lats is None or len(lats) != len(self.navaids):
            lats = self._lats_nav = [n[3] for n in self.navaids]
        i0, i1 = bisect.bisect_left(lats, sul), bisect.bisect_right(lats, norte)
        cruza = oeste > leste                       # área atravessando 180°
        saida = []
        for n in self.navaids[i0:i1]:
            dentro = (n[4] >= oeste or n[4] <= leste) if cruza else (oeste <= n[4] <= leste)
            if dentro:
                saida.append(dict(zip(_CAMPOS_NAV, n)))
                if len(saida) >= limite:
                    break
        return saida

    def buscar(self, codigo, vento_dir=None, vento_kt=None):
        """Dados completos de um aeroporto, com componentes de vento por cabeceira."""
        if not self.pronta or not codigo:
            return None
        a = self.aeroportos.get(codigo.strip().upper())
        if not a:
            return None
        cabeceiras = []
        for p in self._pistas(a["ident"].upper()):
            sup = p["superficie"].upper().split("-")[0].split("/")[0].strip()
            for lado, oposto in (("le", "he"), ("he", "le")):
                ident = p[lado]
                if not ident:
                    continue
                rumo = p[f"{lado}_rumo"]
                if rumo is None:
                    rumo = _rumo_pelo_nome(ident)
                    if rumo is None and p[f"{oposto}_rumo"] is not None:
                        rumo = (p[f"{oposto}_rumo"] + 180) % 360
                comp = componentes_vento(rumo, vento_dir, vento_kt)
                cabeceiras.append({
                    "ident": ident, "rumo": rumo, "comprimento_ft": p["comprimento_ft"],
                    "largura_ft": p["largura_ft"], "superficie": SUPERFICIES.get(sup, p["superficie"] or "---"),
                    "iluminada": p["iluminada"], "elev_ft": p[f"{lado}_elev"],
                    "cabeca_kt": comp[0], "traves_kt": comp[1]})
        melhor = None
        com_vento = [c for c in cabeceiras if c["cabeca_kt"] is not None]
        if com_vento and vento_kt and vento_kt >= 3:
            melhor = max(com_vento, key=lambda c: (c["cabeca_kt"], c["comprimento_ft"] or 0))["ident"]
        frequencias = [{"tipo": TIPOS_FREQ.get(f["tipo"].upper(), f["tipo"]), "descricao": f["descricao"],
                        "mhz": f["mhz"]} for f in self._frequencias(a["ident"].upper())]
        frequencias.sort(key=lambda f: ["ATIS", "Autorização", "Solo", "Torre", "Aproximação",
                                        "Saída"].index(f["tipo"]) if f["tipo"] in
                         ["ATIS", "Autorização", "Solo", "Torre", "Aproximação", "Saída"] else 9)
        return dict(a, cabeceiras=cabeceiras, melhor_cabeceira=melhor, frequencias=frequencias)


def _rumo_pelo_nome(ident):
    digitos = "".join(ch for ch in ident if ch.isdigit())
    if digitos and 1 <= int(digitos) <= 36:
        return int(digitos) * 10 % 360
    return None


def componentes_vento(rumo_pista, vento_dir, vento_kt):
    """(cabeça, través) em nós. Cabeça negativa = cauda; través positivo = da direita."""
    if rumo_pista is None or vento_dir is None or vento_kt is None:
        return None, None
    a = math.radians(vento_dir - rumo_pista)
    return round(vento_kt * math.cos(a), 1), round(vento_kt * math.sin(a), 1)


# =====================================================================
# Diário de bordo
# =====================================================================
class Diario:
    """
    Detecta decolagem e pouso e grava os voos em diario_bordo.json.
    Decolagem: estava no chão e passa a voar com GS > 40 kt.
    Pouso: estava voando e fica no chão com GS < 50 kt por alguns segundos.
    """

    def __init__(self, arquivo=None):
        self.arquivo = arquivo or os.path.join(PASTA, "diario_bordo.json")
        self.voos = self._ler()
        self.no_chao = None
        self.voo_atual = None
        self.chao_desde = None
        self.ultimo_ponto = None

    def _ler(self):
        try:
            with open(self.arquivo, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def _salvar(self):
        try:
            with open(self.arquivo + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.voos, f, ensure_ascii=False, indent=1)
            os.replace(self.arquivo + ".tmp", self.arquivo)
        except Exception:
            pass

    @staticmethod
    def _aeroporto_txt(base, lat, lon):
        a, dist = base.mais_proximo(lat, lon, max_nm=8) if base else (None, None)
        if a:
            return a["icao"], a["nome"]
        if lat is None:
            return "---", None
        return f"{abs(lat):.2f}{'S' if lat < 0 else 'N'} {abs(lon):.2f}{'W' if lon < 0 else 'E'}", None

    def atualizar(self, chao, gs, lat, lon, tempo_sim, aviao, comb_gal, base=None, agora=None):
        """Chamar a cada ciclo. Devolve um texto quando decola ou pousa."""
        if chao is None or gs is None:
            return None
        agora = agora or time.time()
        evento = None
        if self.voo_atual and lat is not None and self.ultimo_ponto:
            self.voo_atual["distancia_nm"] += distancia_nm(self.ultimo_ponto[0], self.ultimo_ponto[1], lat, lon)
        if lat is not None:
            self.ultimo_ponto = (lat, lon)

        if self.no_chao is None:                     # primeira leitura
            self.no_chao = chao
            if not chao:                              # script começou com o avião no ar
                self._iniciar(None, None, tempo_sim, aviao, comb_gal, base, no_ar=True)
            return None

        if self.no_chao and not chao and gs > 40:     # decolou
            self.no_chao = False
            self.chao_desde = None
            self._iniciar(lat, lon, tempo_sim, aviao, comb_gal, base)
            evento = f"Diário: decolagem de {self.voo_atual['origem']}."
        elif not self.no_chao and chao:
            if gs < 50:
                self.chao_desde = self.chao_desde or agora
                if agora - self.chao_desde >= 3:      # pousou de fato (não foi um quique)
                    self.no_chao = True
                    evento = self._finalizar(lat, lon, tempo_sim, comb_gal, base)
        else:
            self.chao_desde = None
            if chao:
                self.no_chao = True
        return evento

    def _iniciar(self, lat, lon, tempo_sim, aviao, comb_gal, base, no_ar=False):
        if no_ar:
            origem, nome = "(já em voo)", None
        else:
            origem, nome = self._aeroporto_txt(base, lat, lon)
        self.voo_atual = {"data": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                          "decolagem_utc": datetime.now(timezone.utc).strftime("%H:%M"),
                          "origem": origem, "origem_nome": nome, "aviao": aviao,
                          "tempo_sim_inicio": tempo_sim, "comb_inicio_gal": comb_gal,
                          "distancia_nm": 0.0, "inicio_real": time.time()}

    def _finalizar(self, lat, lon, tempo_sim, comb_gal, base):
        v = self.voo_atual
        if not v:
            return None
        destino, nome = self._aeroporto_txt(base, lat, lon)
        duracao = None
        if v.get("tempo_sim_inicio") is not None and tempo_sim is not None:
            duracao = max(0, tempo_sim - v["tempo_sim_inicio"])
        registro = {
            "data": v["data"], "decolagem_utc": v["decolagem_utc"],
            "pouso_utc": datetime.now(timezone.utc).strftime("%H:%M"),
            "origem": v["origem"], "origem_nome": v["origem_nome"],
            "destino": destino, "destino_nome": nome, "aviao": v["aviao"],
            "tempo_voo_s": duracao, "tempo_real_s": time.time() - v["inicio_real"],
            "distancia_nm": round(v["distancia_nm"], 1),
            "combustivel_gal": (round(v["comb_inicio_gal"] - comb_gal, 1)
                                if v.get("comb_inicio_gal") is not None and comb_gal is not None else None),
        }
        self.voos.append(registro)
        self._salvar()
        self.voo_atual = None
        return f"Diário: pouso em {destino} registrado."

    def listar(self):
        voos = list(reversed(self.voos))
        total = sum(v.get("tempo_voo_s") or 0 for v in self.voos)
        atual = None
        if self.voo_atual:
            atual = {k: self.voo_atual[k] for k in ("data", "decolagem_utc", "origem", "aviao")}
            atual["distancia_nm"] = round(self.voo_atual["distancia_nm"], 1)
        return {"voos": voos, "total_voos": len(self.voos), "total_horas_s": total, "em_andamento": atual}


# =====================================================================
# METAR / TAF em português
# =====================================================================
COBERTURA = {"FEW": "poucas", "SCT": "esparsas", "BKN": "nublado", "OVC": "encoberto",
             "VV": "céu obscurecido", "SKC": "céu claro", "CLR": "céu claro", "NSC": "sem nuvens significativas",
             "NCD": "sem nuvens", "CAVOK": "CAVOK"}
FENOMENOS = [("TS", "trovoada"), ("SH", "pancadas de"), ("FZ", "congelante"), ("BC", "em bancos"),
             ("MI", "baixo"), ("BL", "soprado"), ("DR", "levantado"), ("VC", "nas vizinhanças"),
             ("DZ", "chuvisco"), ("RA", "chuva"), ("SN", "neve"), ("SG", "grãos de neve"),
             ("GR", "granizo"), ("GS", "granizo fino"), ("PL", "pelotas de gelo"), ("IC", "cristais de gelo"),
             ("UP", "precipitação"), ("BR", "névoa úmida"), ("FG", "nevoeiro"), ("HZ", "névoa seca"),
             ("FU", "fumaça"), ("DU", "poeira"), ("SA", "areia"), ("VA", "cinzas"), ("SQ", "rajadas"),
             ("FC", "funil"), ("SS", "tempestade de areia"), ("DS", "tempestade de poeira"), ("PO", "redemoinhos")]


def traduzir_tempo(wx):
    """'-SHRA BR' -> 'pancadas de chuva fraca, névoa úmida'."""
    if not wx:
        return None
    partes = []
    for grupo in str(wx).split():
        intensidade = ""
        if grupo.startswith("-"):
            intensidade, grupo = " fraca", grupo[1:]
        elif grupo.startswith("+"):
            intensidade, grupo = " forte", grupo[1:]
        palavras, resto = [], grupo
        while resto:
            for cod, txt in FENOMENOS:
                if resto.startswith(cod):
                    palavras.append(txt)
                    resto = resto[len(cod):]
                    break
            else:
                palavras.append(resto)
                break
        if len(palavras) > 1 and palavras[0] == "trovoada":
            palavras = ["trovoada com"] + palavras[1:]
        partes.append(" ".join(palavras) + intensidade)
    return ", ".join(partes)


def _nuvens(lista):
    if not lista:
        return None
    textos = []
    for c in lista:
        cob = (c.get("cover") or "").upper()
        base = c.get("base")
        tipo = f" {c['type']}" if c.get("type") else ""
        if base is not None:
            textos.append(f"{COBERTURA.get(cob, cob)} a {int(base):,} ft{tipo}".replace(",", "."))
        else:
            textos.append(COBERTURA.get(cob, cob))
    return "; ".join(textos)


def _visib_txt(v):
    if v is None or v == "":
        return None
    if isinstance(v, str):
        if v.endswith("+"):
            return f"mais de {v[:-1]} SM"
        try:
            v = float(v)
        except ValueError:
            return v
    if v >= 9999:           # veio em metros
        return "10 km ou mais"
    if v > 50:
        return f"{v / 1000:.1f} km"
    return f"{v:g} SM ({v * 1.609:.1f} km)"


def _vento_txt(wdir, wspd, wgst=None):
    if wspd is None:
        return None
    if wspd == 0:
        return "calmo"
    direcao = "variável" if (wdir in ("VRB", None)) else f"{int(wdir):03d}°"
    return f"{direcao} {int(wspd)} kt" + (f", rajadas {int(wgst)} kt" if wgst else "")


def decodificar_metar(m):
    return {
        "vento": _vento_txt(m.get("wdir"), m.get("wspd"), m.get("wgst")),
        "vento_dir": m.get("wdir") if isinstance(m.get("wdir"), (int, float)) else None,
        "vento_kt": m.get("wspd"),
        "visibilidade": _visib_txt(m.get("visib")),
        "tempo": traduzir_tempo(m.get("wxString")),
        "nuvens": _nuvens(m.get("clouds")),
        "temp": m.get("temp"), "orvalho": m.get("dewp"),
        "qnh": m.get("altim"),
        "categoria": m.get("fltCat"),
        "hora": _hora_utc(m.get("obsTime")),
    }


def _hora_utc(epoch):
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%d %H:%MZ")
    except (TypeError, ValueError, OSError):
        return None


def decodificar_taf(t):
    periodos = []
    for f in t.get("fcsts") or []:
        tipo = f.get("fcstChange") or ("PROB" if f.get("probability") else "Base")
        if f.get("probability"):
            tipo = f"PROB{f['probability']}" + (f" {f['fcstChange']}" if f.get("fcstChange") else "")
        periodos.append({
            "de": _hora_utc(f.get("timeFrom")), "ate": _hora_utc(f.get("timeTo")),
            "inicio_epoch": f.get("timeFrom"), "fim_epoch": f.get("timeTo"),
            "tipo": {"FM": "A partir de", "BECMG": "Mudando para", "TEMPO": "Temporariamente",
                     "Base": "Previsão"}.get(tipo, tipo),
            "vento": _vento_txt(f.get("wdir"), f.get("wspd"), f.get("wgst")),
            "visibilidade": _visib_txt(f.get("visib")),
            "tempo": traduzir_tempo(f.get("wxString")),
            "nuvens": _nuvens(f.get("clouds")),
        })
    return periodos


def metar_do_aviao(brutos, lat=None, lon=None, dia=None):
    """METAR no formato padrão com o clima do simulador na posição do avião."""
    vdir, vvel = brutos.get("vento_dir"), brutos.get("vento_vel")
    temp, visib, qnh = brutos.get("temp"), brutos.get("visib"), brutos.get("pressao")
    zulu = brutos.get("hora_zulu")
    if all(v is None for v in (vdir, vvel, temp, visib, qnh)):
        return None
    partes = ["AVIÃO"]
    if isinstance(zulu, (int, float)):
        dd = int(dia) if isinstance(dia, (int, float)) else datetime.now(timezone.utc).day
        partes.append(f"{dd:02d}{int(zulu) // 3600 % 24:02d}{int(zulu) % 3600 // 60:02d}Z")
    if isinstance(vvel, (int, float)):
        partes.append("00000KT" if vvel < 1 else
                      f"{int(round((vdir or 0) / 10.0) * 10) % 360 or 360:03d}{int(round(vvel)):02d}KT")
    if isinstance(visib, (int, float)):
        partes.append("9999" if visib >= 9999 else f"{int(visib // 100 * 100):04d}")
    precip = brutos.get("precip")
    if isinstance(precip, (int, float)):
        if int(precip) & 4:
            partes.append("RA")
        elif int(precip) & 8:
            partes.append("SN")
    if isinstance(temp, (int, float)):
        t = int(round(temp))
        partes.append(f"{'M' if t < 0 else ''}{abs(t):02d}/////")
    if isinstance(qnh, (int, float)):
        partes.append(f"Q{int(round(qnh)):04d}")
    return " ".join(partes)


# =====================================================================
# Dados de decolagem e pouso (TLR do SimBrief)
# =====================================================================
def extrair_tlr(raiz):
    """Lê <tlr> do OFP do SimBrief. Devolve None se a análise de pista não foi gerada."""
    tlr = raiz.find("tlr")
    if tlr is None:
        return None

    def folhas(el):
        saida = []
        for filho in list(el):
            if len(filho) == 0 and filho.text and filho.text.strip():
                saida.append([filho.tag, filho.text.strip()])
        return saida

    resultado = {}
    for parte, nome in (("takeoff", "decolagem"), ("landing", "pouso")):
        el = tlr.find(parte)
        if el is None:
            continue
        cond = el.find("conditions")
        condicoes = folhas(cond) if cond is not None else []
        planejada = cond.findtext("planned_runway") if cond is not None else None
        pistas = el.findall("runway")
        escolhida = None
        for p in pistas:
            if planejada and (p.findtext("identifier") or "").strip() == planejada.strip():
                escolhida = p
                break
        if escolhida is None and pistas:
            escolhida = pistas[0]
        resultado[nome] = {"condicoes": condicoes,
                           "pista": folhas(escolhida) if escolhida is not None else []}
    return resultado or None


# ======================= Plano de voo do MSFS (.PLN) =======================
import glob as _glob
import re as _re
import xml.etree.ElementTree as _ET

_DMS = _re.compile(r"([NSEW])\s*(\d+)\D+(\d+)\D+([\d.]+)")


def _grau(texto):
    m = _DMS.search(texto or "")
    if not m:
        return None
    h, g, mi, s = m.groups()
    v = int(g) + int(mi) / 60 + float(s) / 3600
    return -v if h in "SW" else v


def _posicao(world):
    """'N33° 54' 41.20",W84° 31' 0.67",+001068.00' -> (lat, lon, alt_ft)."""
    partes = (world or "").split(",")
    if len(partes) < 2:
        return None, None, None
    lat, lon = _grau(partes[0]), _grau(partes[1])
    alt = None
    if len(partes) > 2:
        try:
            alt = float(partes[2])
        except ValueError:
            pass
    return lat, lon, alt


def rumo_verdadeiro(lat1, lon1, lat2, lon2):
    f1, f2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(f2)
    x = math.cos(f1) * math.sin(f2) - math.sin(f1) * math.cos(f2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def ler_pln(caminho):
    """Lê um plano de voo .PLN do MSFS (2020/2024) e devolve origem, destino e fixos."""
    bruto = open(caminho, "rb").read()
    for cod in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            texto = bruto.decode(cod)
            if "<" in texto:
                break
        except UnicodeDecodeError:
            continue
    texto = _re.sub(r"<\?xml[^>]*\?>", "", texto, count=1)
    raiz = _ET.fromstring(texto)
    fp = raiz.find(".//FlightPlan.FlightPlan")
    if fp is None:
        raise ValueError("não é um plano de voo do MSFS")

    def t(nome):
        el = fp.find(nome)
        return el.text.strip() if el is not None and el.text else None

    fixos = []
    for wp in fp.findall("ATCWaypoint"):
        lat, lon, alt = _posicao(wp.findtext("WorldPosition"))
        if lat is None:
            continue
        ident = (wp.findtext("ICAO/ICAOIdent") or wp.get("id") or "").strip()
        fixos.append({"ident": ident, "lat": round(lat, 5), "lon": round(lon, 5),
                      "alt": alt if alt and alt > 50 else None,
                      "tipo": (wp.findtext("ATCWaypointType") or "").strip(),
                      "via": (wp.findtext("ATCAirway") or "").strip() or None,
                      "procedimento": (wp.findtext("DepartureFP") or wp.findtext("ArrivalFP")
                                       or wp.findtext("ApproachTypeFP") or "").strip() or None})
    # pernas, rumos e distância restante até o fim
    total = 0.0
    for i, f in enumerate(fixos):
        if i == 0:
            f["perna_nm"], f["rumo"] = 0.0, None
        else:
            a = fixos[i - 1]
            f["perna_nm"] = round(distancia_nm(a["lat"], a["lon"], f["lat"], f["lon"]), 1)
            f["rumo"] = round(rumo_verdadeiro(a["lat"], a["lon"], f["lat"], f["lon"]))
            total += f["perna_nm"]
    acumulado = 0.0
    for f in fixos:
        acumulado += f["perna_nm"]
        f["restante_nm"] = round(total - acumulado, 1)
    cruzeiro = t("CruisingAlt")
    return {"origem": t("DepartureID"), "destino": t("DestinationID"),
            "titulo": t("Title"), "cruzeiro_ft": float(cruzeiro) if cruzeiro else None,
            "tipo_voo": t("FPType"), "fixos": fixos, "distancia_nm": round(total, 1)}


def pastas_de_planos(pasta_programa):
    casa = os.path.expanduser("~")
    pastas = [os.path.join(pasta_programa, "planos")]
    for nome in ("Documents", "Documentos", "Desktop", "Área de Trabalho", "Downloads",
                 os.path.join("OneDrive", "Documents"), os.path.join("OneDrive", "Documentos"),
                 os.path.join("OneDrive", "Desktop"), os.path.join("OneDrive", "Área de Trabalho")):
        pastas.append(os.path.join(casa, nome))
    return [p for p in pastas if os.path.isdir(p)]


def pln_mais_recente(pastas):
    achados = []
    for p in pastas:
        achados += _glob.glob(os.path.join(p, "*.pln")) + _glob.glob(os.path.join(p, "*.PLN"))
    achados = list({os.path.normcase(a): a for a in achados}.values())
    return max(achados, key=os.path.getmtime) if achados else None
