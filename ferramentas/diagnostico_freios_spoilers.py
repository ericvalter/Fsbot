"""
Diagnóstico: quais comandos do simulador mexem no AUTOBRAKE e nos GROUND SPOILERS
do avião atual (o A400M ignorou os comandos padrão).

Uso (com o simulador aberto e o avião carregado):
    py ferramentas\\diagnostico_freios_spoilers.py

Para cada comando, o script mostra o valor antes e depois e pergunta se mudou
algo na cabine. Responda s (sim), n (não) ou só Enter (não vi). No fim, copie
o resumo e mande no chat.
"""
import time

from SimConnect import SimConnect, AircraftRequests, AircraftEvents

VARIAVEIS = ("AUTO_BRAKE_SWITCH_CB", "SPOILERS_ARMED", "SPOILERS_HANDLE_POSITION")

# (evento, valor ou None, descrição)
TESTES = [
    ("INCREASE_AUTOBRAKE_CONTROL", None, "autobrake +1"),
    ("DECREASE_AUTOBRAKE_CONTROL", None, "autobrake -1"),
    ("SET_AUTOBRAKE_CONTROL", 2, "autobrake = 2"),
    ("SET_AUTOBRAKE_CONTROL", 0, "autobrake = 0"),
    ("SPOILERS_ARM_ON", None, "spoilers armar"),
    ("SPOILERS_ARM_OFF", None, "spoilers desarmar"),
    ("SPOILERS_ARM_TOGGLE", None, "spoilers alternar (1ª vez)"),
    ("SPOILERS_ARM_TOGGLE", None, "spoilers alternar (2ª vez)"),
    ("SPOILERS_ARM_SET", 1, "spoilers armar (SET 1)"),
    ("SPOILERS_ARM_SET", 0, "spoilers desarmar (SET 0)"),
]


def ler_tudo(aq):
    saida = {}
    for nome in VARIAVEIS:
        try:
            saida[nome] = aq.get(nome)
        except Exception as ex:
            saida[nome] = f"erro ({ex})"
    return saida


def main():
    sm = SimConnect()
    aq = AircraftRequests(sm, _time=0)
    ae = AircraftEvents(sm)
    try:
        titulo = aq.get("TITLE")
    except Exception:
        titulo = None
    print(f"Avião: {titulo!r}\n")
    print("Valores iniciais:", ler_tudo(aq), "\n")
    resumo = []
    for evento, valor, descricao in TESTES:
        input(f"Enter para testar {evento}{'' if valor is None else f'({valor})'} — {descricao}...")
        antes = ler_tudo(aq)
        try:
            ev = ae.find(evento)
            if ev is None:
                raise RuntimeError("evento não existe na biblioteca")
            ev() if valor is None else ev(valor)
            erro = None
        except Exception as ex:
            erro = str(ex)
        time.sleep(1.0)
        depois = ler_tudo(aq)
        mudou = {k: (antes[k], depois[k]) for k in VARIAVEIS if antes[k] != depois[k]}
        print(f"   variáveis que mudaram: {mudou or 'nenhuma'}" + (f"   ERRO: {erro}" if erro else ""))
        cabine = input("   Mudou algo na cabine? (s/n/Enter): ").strip().lower()[:1] or "?"
        resumo.append(f"{evento}{'' if valor is None else f'({valor})'}: vars={mudou or '-'} cabine={cabine}"
                      + (f" erro={erro}" if erro else ""))
    print("\n===== RESUMO (copie e mande no chat) =====")
    print(f"Avião: {titulo!r}")
    for linha in resumo:
        print(linha)
    sm.exit()


if __name__ == "__main__":
    main()
