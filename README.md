# Piloto auxiliar para o Microsoft Flight Simulator

Script em Python que se conecta ao MSFS (2020/2024) pelo SimConnect e:

- **Acelera a simulação conforme a estabilidade do avião**: sobe por etapas
  (1x → 2x → 4x → 8x → 16x) enquanto o avião está estável e cai direto para 1x
  quando ele começa a oscilar. Estabilidade é medida pela *velocidade* de mudança
  do bank, do pitch e da VS — uma subida firme não desacelera; curvas ficam em 2x.
  Também cai para 1x se o avião **balança** de um lado para o outro, mesmo devagar, e só
  volta a acelerar depois de 60 s de voo calmos. Uma falha curta de leitura do simulador
  (até 2 s, com o avião estável) não mexe na taxa.
- **Mantém o HDG no curso da rota** (para voar com o AP em modo HDG): HDG = CRS +
  interceptação − deriva do vento, girando o knob de HDG (`HEADING_BUG_INC/DEC`).
- **Reduz a taxa antes de a curva de cada waypoint começar** e só libera quando ela termina.
- **Modos de parada:** em "Parada da simulação" (telas *Voo* e *Rota*) escolha **Rampa / distância** (padrão), **Ponto** (pelo nome) ou **Nº de pontos** (para depois de o avião atingir N pontos da rota; a lista da Rota mostra o número de cada ponto).
- **Parar num ponto escolhido:** na tela *Voo*, em "Parar no ponto", digite um fixo da rota ou um aeroporto (ex.: `PORTA` ou `SBGR`). O programa para a 1 NM dele, ou logo depois de passar por ele, e ignora a regra abaixo.
- **Quando chega o sinal de rampa** (glideslope do ILS ou glidepath do GPS, o *vertical path*), a menos de 50 NM do destino, desce para 1x, traz o simulador para a frente e aperta ESC. Se o sinal não vier, faz o mesmo a 10 NM do destino. Desligando "Parar quando o sinal de rampa chegar" na janela de ajustes, volta a parar a 30 NM.
- **Responde ao ATC do simulador** (MSFS 2024): com a janela do ATC aberta, identifica quando o ATC espera resposta e aperta Enter. Também completa a troca de frequência. Pedidos e o cumprimento das instruções (altitude, proa) continuam com você. Liga e desliga em *Início > Rádio ATC*. Se alguma mensagem ficar sem resposta, o texto dela está em `atc.log`.
- **Altitude e QNH pela tela** (*Início* e *Rota*): troca a altitude selecionada no piloto automático e a pressão do altímetro, na hora (**Mudar agora**) ou depois de passar por um ponto (**Programar**). O QNH aceita hPa (1013) ou inHg (29.92). **Mudar agora** só gira o seletor de altitude: você inicia a subida ou a descida.
- **STD automático na subida** (*Início* e *Rota*, ligado de início): ao passar da altitude escolhida (padrão 18000 pés), o altímetro vai para STD.
- **QNH do destino na descida** (*Início* e *Rota*, ligado de início): ao descer pela altitude escolhida (padrão 18000 pés, separada da subida), o altímetro sai do STD para o QNH do destino: o do METAR ou, se ele falta ou não combina com o clima do simulador, a pressão do simulador onde o avião está. Confira com o ATIS antes de pousar.
- **Altitude em cada ponto** (*Rota*, com o SimBrief): toque num ponto da lista para mudar a altitude dele. Com **Ajustar a altitude em cada ponto** ligado, a cada passagem o seletor recebe a altitude do próximo ponto. Confira na carta: o programa não conhece as altitudes mínimas.
- **Subir e descer sozinho em cada ponto** (*Rota*, desligado de início): quando o seletor muda num ponto, o avião começa a subir ou descer (FLC; nos Airbus A321LR e A400M, CLB e DES, que seguem o FMC; em HDG o avião só aceita OP CLB e OP DES, então deixe em NAV). Pode ligar no meio do voo: se o ponto atual já pede outra altitude, começa na hora. Antes do primeiro uso em cada avião, nivelado e com o piloto automático ligado, selecione outra altitude e toque em **Testar**: o programa acha o comando que funciona e guarda. Não age no chão, perto do solo, com o piloto automático desligado nem com a aproximação armada. A potência continua com você, se não houver autothrottle.
- **Pontos a mais na rota** (*Rota*): **+ Ponto** acrescenta qualquer ponto pelo nome (ou pelas coordenadas da carta) e **+ Aproximação** traz os pontos e as altitudes das cartas de aproximação do destino, da base do simulador (precisa estar conectado). O HDG automático segue a rota mudada; o FMS do avião não muda, então em NAV ponha os mesmos pontos nele. As mudanças ficam salvas até você gerar outro plano.
- **ESC do jogador** desce para 1x e para a aceleração.
- **Interface única** (PC e tablet): telas Voo (preparar e conectar), Painel (igual ao
  terminal) e Ajustes (limites, *Salvar*, *Restaurar padrão*, *Testar ESC*).

- **Flight Bag no tablet** (navegador, mesma rede Wi-Fi), no estilo do tablet do MSFS:
  tela inicial com apps, barra de status e barra fixa com **Play/Pause** e a
  **distância até o destino** (vermelha a 30 NM). Apps:
  - **Mapa**: avião, rota do plano, rastro, próximo waypoint, destino e faixa de dados
  - **Plano de voo**: último plano do SimBrief (navlog, combustível, pesos, progresso);
    a distância até o destino passa a ser pela rota
  - **Clima**: condições no avião (simulador) e METAR/TAF de origem, destino e alternado
  - **Aeronave**: velocidades, altitude, combustível, peso, COM1/NAV1, horas
  - **Checklists**: editáveis, com marcação por fase
  - **Calculadoras**: descida (ponto de início e razão), combustível, pressão,
    temperatura e componente de vento na pista
  - **Notas**: bloco de notas com carimbo de hora e posição
  - **Piloto auxiliar**: estabilidade, HDG, HDG automático, despausar e eventos
  - **Aeroportos**: pistas (comprimento, piso, vento de cabeça e través em cada
    cabeceira), frequências, elevação e METAR/TAF; base pública OurAirports,
    baixada uma vez na pasta `dados_aeroportos/`
  - **Rota com ou sem SimBrief**: na tela Rota, escolha entre o plano do SimBrief
    (rota completa, perfil vertical, combustível) e o do simulador (GPS do avião:
    fixo anterior, próximo e destino, com distâncias e tempos, também no mapa). Para ver
    a rota inteira nesse modo, salve o plano no EFB do simulador como .PLN (na pasta
    `planos` do Fsbot, Documentos, Área de Trabalho ou Downloads): o tablet lê o
    arquivo mais recente e mostra todos os fixos
  - **Potência**: manete, N1 e torque de cada motor e autothrottle; marcando uma vez
    as posições (TOGA, MCT/FLEX, MCL, IDLE) de cada avião, o tablet mostra o nome
    da posição atual (também no topo da tela)
  - **Autobrake e ground spoilers**: botões para subir/descer o autobrake e
    armar/desarmar os spoilers (comandos padrão do simulador; alguns aviões ignoram)
  - **Cartas**: ADC, PDC, SID, STAR, IAC, VAC… oficiais e gratuitas do Brasil, EUA,
    Espanha, Portugal, França, Reino Unido, Holanda, Bélgica, República Tcheca, Hungria,
    Noruega, Eslovênia e Estônia; nos outros países, links para procurar. As dos EUA
    baixam um índice grande na primeira vez em cada ciclo (28 dias). São do mundo real e
    podem diferir do simulador. Só o Brasil (DECEA, API AISWEB) precisa de chave gratuita (API KEY + API PASS), pedida ao DECEA em
    aisweb.decea.mil.br → Publicações → API; digite-a no tablet ou em
    `AISWEB_CHAVE`/`AISWEB_SENHA`. Os PDFs ficam guardados em `dados_aeroportos/cartas/`
  - **Espaços aéreos** (Brasil) no mapa: TMA, CTR, ATZ, FIZ e áreas restritas,
    proibidas e perigosas, com limites inferior e superior; do GEOAISWEB (DECEA),
    sem cadastro, renovados a cada 28 dias (ciclo AIRAC)
  - **Diário de bordo**: cada decolagem e pouso registrados sozinhos em `diario_bordo.json`
  - Também: perfil vertical da rota com o avião, vento previsto por fixo, dados de
    decolagem e pouso do SimBrief (Runway Analysis), METAR/TAF em português,
    "METAR do avião" com o clima do simulador, tanques, consumo e autonomia,
    cronômetro (tempo de voo ou real) e camada VOR/NDB no mapa (a partir do zoom 7)

**Alarme do piloto automático** (`VERIFICAR_AP`): se o AP desligar em voo, aparece uma
faixa vermelha na janela e no tablet, com bipes, até você tocar em "ciente"; na taxa
automática o script também desce para 1x e pausa a aceleração. Não alarma no chão nem
a menos de `AP_SILENCIO_PERTO_NM` (15 NM) do destino, onde é normal desligar para pousar.

**Pausa quando o piloto automático desliga** (`AP_PAUSAR`): nessa mesma situação o script
também **pausa o simulador**. Liga e desliga em *Voo > Opções > Pausar se o piloto automático
desligar*. Não pausa a menos de `AP_PAUSAR_ALTURA_FT` (1500 pés) do solo; esse limite e o de
15 NM mudam em *Mais ajustes*. Para continuar: tecla Pause ou o botão Despausar. Pausa uma
vez por desligamento: despausando com o AP desligado, você voa na mão sem nova pausa.

**A321LR (MSFS 2024)**: o piloto automático é lido pelas variáveis do próprio avião
(`airbus_inibuilds.py`). A tela *Voo* mostra "Piloto automático: LIGADO (AP1, NAV)".
Nesse avião, o desvio da rota só é medido com o SimBrief ou um .PLN ativo.

**Fonte ativa da rota**: o botão SimBrief / Simulador (GPS) da tela *Rota* (ou a escolha da tela *Voo*)
define de onde vêm o próximo ponto, a distância, o curso, o desvio e o HDG automático.

**Alarme de desvio da rota** (`VERIFICAR_ROTA`): se o avião ficar mais de
`DESVIO_ALARME_NM` (2 NM) fora da linha da perna atual do GPS por 10 s, a mesma faixa
vermelha pisca na janela e no tablet, dizendo quantas milhas e para que lado. "Ciente"
silencia até o avião voltar para perto da rota. Não vale com o HDG em modo manual (você
desviando de propósito) nem no chão.

Antes do alarme, a taxa já cai aos poucos conforme o desvio (`REDUZIR_POR_DESVIO`), em
frações do limite do alarme: até 25% livre, 25–50% no máximo 4x, 50–75% no máximo 2x,
acima de 75% 1x. Se o alarme continuar por `DESVIO_PAUSA_S` (60 s) sem "ciente", o
script desce para 1x e **pausa o simulador** (`DESVIO_PAUSAR`).

**Alarme de stall** (`VERIFICAR_STALL`): com o aviso de stall do simulador, a faixa
vermelha mostra "STALL!" com bipes e, na taxa automática, o script desce na hora para 1x
e pausa a aceleração. Some sozinho 3 s depois que o aviso termina.

O botão **TAXA AUTOMÁTICA/MANUAL** (janela, tablet ou tecla M) desliga o controle
da aceleração: em manual o script não manda nenhum comando de taxa (nem ao apertar
ESC) e você controla a taxa no simulador; HDG, painel e tablet continuam. A ação
dos 30 NM do destino continua valendo. A escolha fica salva.

Na janela de aceleração, o botão **TABLET LIGADO/DESLIGADO** liga ou desliga a
coleta de informações para o tablet (servidor web e leituras extras do simulador).
Desligado, sobra só o acelerador. A escolha fica salva para a próxima vez.

Taxa máxima por avião: Cessna 172 = 16x, A400M = 8x, demais = 8x
(`TAXA_MAXIMA_POR_AVIAO`).


## Abrir com dois cliques (sem VS Code e sem janela preta)

1. Uma vez só: dê dois cliques em `Criar atalho.bat`. Ele cria o ícone **FlightBag** na
   Área de Trabalho. Rode de novo se mudar a pasta de lugar ou trocar o Python.
2. Daí em diante, abra pelo ícone. O programa roda em segundo plano e a interface abre no
   navegador. Se já estiver aberto, o ícone só mostra a interface de novo.
3. Para encerrar: tela **Voo** → **Encerrar o programa**. Fechar só a aba do navegador
   não encerra, porque o tablet pode estar usando.

Se algo der errado ao abrir, aparece uma caixa de aviso, e os detalhes ficam em
`flightbag.log`. Para ver a janela preta com o painel, rode `FlightBag.bat janela`.
O `FlightBag.bat` procura o Python (`.venv`, `venv`, `py`, `python`) e instala o
`SimConnect` se faltar.

## Como usar (versão nova: preparar o voo e depois conectar)

1. Rode `py piloto_auxiliar_msfs.py`. A interface abre no navegador do PC (endereço
   `http://localhost:8765`); o tablet usa o mesmo endereço com o IP do PC.
   Com `pip install pywebview`, ela abre numa **janela própria**, sem cara de navegador.
2. Tela **Voo**:
   - **1. Plano de voo**: SimBrief, um arquivo `.PLN` salvo pelo EFB, só o ICAO do
     destino, ou o GPS do avião. A escolha define o destino e a distância usados.
   - **2. Opções**: acelerar automaticamente, informações para o tablet, alarmes
     (e **Mais ajustes**, com todos os limites).
   - **3. Simulador**: **Conectar ao simulador** e **Parar e desconectar** (a
     simulação volta para 1x ao desconectar). Dá para desconectar e conectar de novo
     sem fechar o programa.
3. Ctrl+C no terminal (ou fechar a janela própria) encerra o programa, desconectando
   antes.

Há **uma interface só**, a mesma no PC e no tablet (tela **Painel** = o mesmo painel do
terminal). `CONECTAR_AO_ABRIR = True` conecta sozinho ao abrir;
`PAINEL_NO_TERMINAL = False` deixa o terminal quieto.

## Requisitos

- Windows, com o Microsoft Flight Simulator aberto e em voo
- Python 3
- `pip install SimConnect`
- Opcional: `pip install keyboard` (atalho Ctrl+Shift+P e ESC do jogador com o
  simulador em foco; pode exigir o terminal como administrador)

## Uso

```
python piloto_auxiliar_msfs.py
```

Ao iniciar, o terminal mostra o endereço do tablet (ex.: `http://192.168.0.10:8765`).
Abra no navegador do tablet, na mesma rede Wi-Fi. Na primeira vez, o Windows pergunta
se o Python pode usar a rede: permita em **redes privadas**. Para o plano de voo,
digite seu usuário do SimBrief na aba *Plano de voo*.

Teclas no terminal: **P** pausa/retoma a aceleração, **D** despausa o simulador,
**Ctrl+C** sai.

**Só no modo HDG:** o programa só gira o knob de HDG quando o piloto automático está no
modo **HDG** (`AUTOPILOT HEADING LOCK`). Em NAV, LNAV, GPS ou outro modo, ele não mexe no HDG.
Ao voltar para HDG, recomeça a seguir a rota. Dá para desligar essa trava na janela de
ajustes (`SO_EM_MODO_HDG`).

**Botões − e +:** ao lado da taxa (SIM Nx), na interface do PC e do tablet, diminuem e
aumentam a taxa da simulação. Só funcionam com a **taxa manual** ligada (toque na caixa da
taxa para trocar); no automático ficam apagados.

**Pausa da aceleração:** em pausa o programa **não mexe na taxa da simulação de jeito
nenhum**, nem para subir nem para descer. Isso vale também para os alarmes (piloto automático,
stall, desvio), o ESC, a chegada a 30 NM e o desconectar: a taxa fica como você deixar. Os
alarmes, o HDG e a pausa do simulador continuam funcionando.

Os ajustes salvos na janela ficam em `ajustes_piloto.json`, na mesma pasta.

## Ferramentas (`ferramentas/`)

Scripts usados durante o desenvolvimento:

Os módulos `efb_dados.py` (base de aeroportos, diário, METAR/TAF) e
`dados_decea.py` (cartas e espaços aéreos do DECEA) e `cartas_mundo.py` (cartas dos
outros países) precisam ficar na mesma pasta
do script.

| Arquivo | Para que serve |
|---|---|
| `teste_conexao_msfs.py` | Testa a conexão e mostra as leituras ao vivo, sem mexer em nada |
| `diagnostico_hdg.py` / `diagnostico_hdg2.py` | Descobrem qual comando de HDG o avião aceita |
| `sincronizar_hdg_crs.py` | Versão antiga: só sincroniza HDG = CRS |
| `acelerador_msfs.py` | Primeira versão do acelerador |
