"""
Mudanças do jogador na rota do SimBrief: altitude de cada ponto, pontos a mais (inclusive os das
cartas de aproximação) e pontos tirados.

O plano baixado nunca é alterado: aplicar() devolve uma cópia com as mudanças, e é essa cópia que o
programa inteiro usa (HDG, próximo ponto, distâncias, mapa, perfil). Só biblioteca padrão.
"""
import json
import math
import os
import re
import threading

from efb_dados import distancia_nm, rumo_verdadeiro

ALT_MIN, ALT_MAX = 100, 49000       # pés
MESMO_PONTO_NM = 1.0                # mesmo nome e mais perto que isso: é o mesmo ponto
NAO_TIRA = ("TOC", "TOD")


def ident(f):
    return (f.get("ident") or "").upper()


def tem_posicao(f):
    return f.get("lat") is not None and f.get("lon") is not None


def chave_do_plano(plano):
    """Identifica o plano: se o jogador gerar outro no SimBrief, as mudanças antigas não valem."""
    return [plano.get("origem"), plano.get("destino"),
            [[f.get("ident"), f.get("lat"), f.get("lon"), f.get("alt")] for f in plano["fixos"]]]


def ler_altitude(valor):
    """'8000' -> 8000 (pés). None se vazio. ValueError com a mensagem se não serve."""
    if valor is None or not str(valor).strip():
        return None
    txt = str(valor).strip().upper().replace(" ", "")
    try:
        alt = float(txt[2:]) * 100 if txt.startswith("FL") else float(txt.replace(",", "."))
        alt = int(round(alt))
    except (ValueError, OverflowError):
        raise ValueError("Altitude inválida: digite em pés (ex.: 8000) ou FL (ex.: FL350).") from None
    if not ALT_MIN <= alt <= ALT_MAX:
        raise ValueError(f"Altitude fora do permitido ({ALT_MIN} a {ALT_MAX} pés).")
    return alt


def _um_lado(txt, positivo, negativo, limite):
    """'S2254.5', '-22.908', 'S22 54 30' -> graus."""
    sinal = -1 if negativo in txt or txt.strip().startswith("-") else 1
    nums = re.findall(r"\d+(?:\.\d+)?", txt)
    if not nums or len(nums) > 3:
        raise ValueError
    if len(nums) == 1 and (positivo in txt or negativo in txt):
        inteiro = nums[0].split(".")[0]
        graus_dig = 2 if limite == 90 else 3
        if len(inteiro) == graus_dig + 2:                           # 2254.5 = 22° 54.5'
            nums = [inteiro[:graus_dig], nums[0][graus_dig:]]
        elif len(inteiro) == graus_dig + 4:                         # 225430 = 22° 54' 30"
            nums = [inteiro[:graus_dig], inteiro[graus_dig:graus_dig + 2], nums[0][graus_dig + 2:]]
    partes = [float(n) for n in nums]
    if any(p >= 60 for p in partes[1:]):
        raise ValueError
    graus = sum(p / 60 ** i for i, p in enumerate(partes))
    if graus > limite:
        raise ValueError
    return sinal * graus


def ler_coordenadas(txt):
    """Coordenadas como na carta ("S22 54.5 W043 12.3", "22°54'30\\"S 043°12'18\\"W") ou decimais
    ("-22.908, -43.205"). Devolve (lat, lon); ValueError com a mensagem se não entendeu."""
    t = (txt or "").upper().replace("O", "W")                       # O de oeste
    t = re.sub(r"(\d),(\d)", r"\1.\2", t) if re.search(r"[NSEW]", t) else t
    try:
        m = re.fullmatch(r"\s*([NS][^NSEW]*|[^NSEW]*[NS])[\s,;/]*([EW][^NSEW]*|[^NSEW]*[EW])\s*", t)
        if m:
            return _um_lado(m[1], "N", "S", 90), _um_lado(m[2], "E", "W", 180)
        m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)[\s,;]+(-?\d+(?:\.\d+)?)\s*", t)
        if m and abs(float(m[1])) <= 90 and abs(float(m[2])) <= 180:
            return float(m[1]), float(m[2])
    except ValueError:
        pass
    raise ValueError("Não entendi as coordenadas. Exemplos: S22 54.5 W043 12.3 ou -22.908, -43.205.")


def afastamento(p, rota):
    """NM do ponto até o ponto mais perto da rota."""
    return min((distancia_nm(p["lat"], p["lon"], f["lat"], f["lon"]) for f in rota if tem_posicao(f)),
               default=0.0)


class Edicao:
    """As mudanças de um plano. Guardadas em arquivo, para sobreviver a fechar o programa."""

    def __init__(self, arquivo):
        self.arquivo = arquivo
        self.trava = threading.RLock()
        self.original = None
        self.itens = []             # em ordem: {"o": índice no original, "alt"?} ou ponto novo {"n": id, ...}
        self.versao = 0
        self._proximo = 1

    # ---- abrir e guardar ----
    def abrir(self, original):
        """Chamar com cada plano baixado. Devolve (plano com as mudanças, se havia mudanças de outro)."""
        with self.trava:
            self.original = original
            self._zerar()
            perdidas = False
            try:
                with open(self.arquivo, encoding="utf-8") as f:
                    salvo = json.load(f)
                if salvo.get("chave") == json.loads(json.dumps(chave_do_plano(original))):
                    self.itens = [i for i in salvo["itens"]
                                  if "n" in i or 0 <= i["o"] < len(original["fixos"])]
                    self._proximo = max([i["n"] for i in self.itens if "n" in i], default=0) + 1
                else:
                    perdidas = True
                plano = self.aplicar()
            except FileNotFoundError:
                plano = self.aplicar()
            except Exception:                           # arquivo estragado: fica o plano do SimBrief
                self._zerar()
                plano = self.aplicar()
            if perdidas:
                self._salvar()
            self.versao += 1
            return plano, perdidas

    def _zerar(self):
        self.itens = [{"o": i} for i in range(len(self.original["fixos"]))]
        self._proximo = 1

    def _salvar(self):
        try:
            if not self.mudou():
                if os.path.exists(self.arquivo):
                    os.remove(self.arquivo)
                return
            with open(self.arquivo + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"chave": chave_do_plano(self.original), "itens": self.itens}, f, ensure_ascii=False)
            os.replace(self.arquivo + ".tmp", self.arquivo)
        except OSError as ex:
            print(f"edicao_rota: não consegui guardar as mudanças: {ex}", flush=True)

    def mudou(self):
        return self.itens != [{"o": i} for i in range(len(self.original["fixos"]))]

    def concluir(self):
        """Depois de mudar os itens: guarda e devolve o plano novo."""
        self._salvar()
        self.versao += 1
        return self.aplicar()

    def restaurar(self):
        self._zerar()
        return self.concluir()

    # ---- plano com as mudanças ----
    def aplicar(self):
        orig = self.original
        fixos, antes = [], None             # antes = índice original do fixo anterior (None = ponto novo)
        pos = {"lat": orig.get("origem_lat"), "lon": orig.get("origem_lon")}
        for k, item in enumerate(self.itens):
            if "o" in item:
                f = dict(orig["fixos"][item["o"]], uid=f"o{item['o']}")
                if "alt" in item:
                    f.update(alt_original=f.get("alt"), alt=item["alt"], alt_mudada=True)
                mesma_perna = item["o"] == 0 if k == 0 else antes == item["o"] - 1
                antes = item["o"]
            else:
                f = {"ident": item["ident"], "nome": None, "tipo": "wpt", "lat": item["lat"],
                     "lon": item["lon"], "alt": item.get("alt"), "uid": f"n{item['n']}", "novo": True,
                     "carta": item.get("carta"), "rumo": None, "perna_nm": None, "tempo_total_s": None,
                     "via": None, "vento_dir": None, "vento_kt": None, "oat": None}
                mesma_perna, antes = False, None
            if not mesma_perna and tem_posicao(f) and tem_posicao(pos):
                f["perna_nm"] = distancia_nm(pos["lat"], pos["lon"], f["lat"], f["lon"])
                decl = self._declinacao(k)
                if decl is not None and f["perna_nm"] > 0.1:
                    f["rumo"] = (rumo_verdadeiro(pos["lat"], pos["lon"], f["lat"], f["lon"]) - decl) % 360
            if tem_posicao(f):
                pos = f
            fixos.append(f)
        restante = 0.0
        for f in reversed(fixos):
            f["restante_nm"] = restante
            restante += f["perna_nm"] or 0.0
        novo = dict(orig, fixos=fixos, mudado=self.mudou(), versao=self.versao)
        if novo["mudado"] and orig.get("distancia_nm"):
            novo["distancia_nm"] = orig["distancia_nm"] + restante - sum(f.get("perna_nm") or 0.0
                                                                         for f in orig["fixos"])
        return novo

    def _declinacao(self, k):
        """Declinação perto do item k, pela diferença entre o rumo verdadeiro e o magnético do SimBrief."""
        fixos = self.original["fixos"]
        perto = next((i["o"] for i in self.itens[k:] if "o" in i), len(fixos) - 1)
        for j in sorted(range(1, len(fixos)), key=lambda j: abs(j - perto)):
            a, b = fixos[j - 1], fixos[j]
            if b.get("rumo") is None or not (tem_posicao(a) and tem_posicao(b)) or (b.get("perna_nm") or 0) < 3:
                continue
            d = rumo_verdadeiro(a["lat"], a["lon"], b["lat"], b["lon"]) - b["rumo"]
            d = (d + 180) % 360 - 180
            if abs(d) <= 60:
                return d
        return None

    # ---- mudanças (chamar com a trava; primeiro = índice do próximo ponto do avião) ----
    def indice(self, uid):
        for k, i in enumerate(self.itens):
            if uid == (f"o{i['o']}" if "o" in i else f"n{i['n']}"):
                return k
        return None

    def ultimo(self, fixos):
        """Até onde dá para pôr pontos: antes do aeroporto de destino, se ele fecha a lista."""
        n = len(fixos)
        return n - 1 if n and eh_destino(fixos, n - 1, self.original.get("destino")) else n

    def mudar_altitude(self, k, alt, adiante=False):
        """alt None = volta à do SimBrief. adiante: leva junto os pontos seguintes que estavam no
        mesmo nível. Devolve quantos pontos mudaram."""
        fixos = self.aplicar()["fixos"]
        alvos = [k]
        if adiante:
            for j in range(k + 1, len(fixos)):
                if fixos[j].get("alt") != fixos[k].get("alt"):
                    break
                alvos.append(j)
        for j in alvos:
            item = self.itens[j]
            if "n" in item:
                item["alt"] = alt
            elif alt is None or alt == self.original["fixos"][item["o"]].get("alt"):
                item.pop("alt", None)
            else:
                item["alt"] = alt
        return len(alvos)

    def melhor_lugar(self, p, fixos, primeiro):
        """Índice em que o ponto entra com o menor desvio, sem mexer no que já foi voado."""
        melhor, custo = self.ultimo(fixos), None
        for k in range(primeiro, self.ultimo(fixos) + 1):
            a = next((f for f in reversed(fixos[:k]) if tem_posicao(f)), None)
            if a is None and self.original.get("origem_lat") is not None:
                a = {"lat": self.original["origem_lat"], "lon": self.original["origem_lon"]}
            b = next((f for f in fixos[k:] if tem_posicao(f)), None)
            c = sum(distancia_nm(x["lat"], x["lon"], p["lat"], p["lon"]) for x in (a, b) if x)
            if a and b:
                c -= distancia_nm(a["lat"], a["lon"], b["lat"], b["lon"])
            if custo is None or c < custo - 0.01:
                melhor, custo = k, c
        return melhor

    def por(self, k, p, alt=None, carta=None):
        item = {"n": self._proximo, "ident": p["nome"], "lat": p["lat"], "lon": p["lon"], "alt": alt}
        if carta:
            item["carta"] = carta
        self._proximo += 1
        self.itens.insert(k, item)

    def por_aproximacao(self, pontos, carta, primeiro):
        """Põe os pontos da carta no fim da rota, antes do destino. Se a rota já passa por um deles,
        a aproximação começa ali e os pontos que sobravam até o destino saem. Troca a aproximação
        posta antes. Devolve (quantos entraram, quantos já estavam, nomes tirados)."""
        self.itens = [i for k, i in enumerate(self.itens) if k < primeiro or not i.get("carta")]
        fixos = self.aplicar()["fixos"]
        fim = self.ultimo(fixos)

        def na_rota(p, desde):
            return next((k for k in range(desde, fim) if ident(fixos[k]) == p["nome"] and tem_posicao(fixos[k])
                         and distancia_nm(fixos[k]["lat"], fixos[k]["lon"], p["lat"], p["lon"]) < MESMO_PONTO_NM),
                        None)
        inicio = next(((i, k) for i, k in ((i, na_rota(p, primeiro)) for i, p in enumerate(pontos))
                       if k is not None), None)
        tirados = []
        if inicio is None:
            base, resto = self.itens[:fim], pontos
            ja = 0
        else:
            i, k = inicio
            base, resto, ja = self.itens[:k + 1], pontos[i + 1:], 1
            nomes = {p["nome"] for p in resto}
            for j in range(k + 1, fim):
                if ident(fixos[j]) in NAO_TIRA:
                    base.append(self.itens[j])          # TOC/TOD: marcas do perfil, não pontos de curva
                elif ident(fixos[j]) not in nomes:
                    tirados.append(ident(fixos[j]))
            if pontos[i].get("alt"):
                self._alt_do_item(self.itens[k], pontos[i]["alt"])
        cauda = self.itens[fim:]
        self.itens = base
        for p in resto:
            self.por(len(self.itens), p, p.get("alt"), carta)
        self.itens += cauda
        return len(resto), ja, tirados

    def _alt_do_item(self, item, alt):
        if "n" in item or alt != self.original["fixos"][item["o"]].get("alt"):
            item["alt"] = alt


def eh_destino(fixos, k, destino):
    f = fixos[k]
    return k == len(fixos) - 1 and (f.get("tipo") == "apt" or (destino and ident(f) == destino.upper()))


def altitude_a_seguir(fixos, k, destino, dist_prox):
    """Altitude para o seletor com o avião indo para fixos[k]: a do próximo ponto que tem altitude.
    Devolve (altitude em centenas de pés arredondada para cima, ponto) ou (None, None).

    - TOC e TOD contam pela posição deles na perna (dist_prox = NM do avião até fixos[k]): até
      passar pelo TOD fica a altitude de cruzeiro.
    - O aeroporto de destino fica de fora, a não ser que o jogador tenha posto uma altitude nele:
      a altitude do SimBrief ali é a do chão."""
    alvo = fixos[k]
    while k > 0 and ident(fixos[k - 1]) in NAO_TIRA and tem_posicao(fixos[k - 1]):
        marca = fixos[k - 1]
        if dist_prox <= distancia_nm(marca["lat"], marca["lon"], alvo["lat"], alvo["lon"]):
            break                                       # essa marca já passou
        k -= 1
    for j in range(k, len(fixos)):
        f = fixos[j]
        if eh_destino(fixos, j, destino) and not f.get("alt_mudada"):
            continue
        if isinstance(f.get("alt"), (int, float)) and f["alt"] > 0:
            alt = math.ceil(round(f["alt"]) / 100) * 100
            if ALT_MIN <= alt <= ALT_MAX:
                return alt, f
    return None, None
