# Roteiro de teste real de interoperabilidade (softphone SIP)

Cópia operacional da §10 da spec (`docs/specs/2026-12-07-microsip-softphone-v2.md`), em forma de checklist para imprimir ou
preencher. A suíte automática (`cd microsip && python -m unittest discover`) cobre a lógica com servidor SIP falso;
este roteiro cobre o que só um servidor real mostra (NAT, codecs, comportamento de espera, DTMF em IVR, placa de som).

Data: ____/____/______  Testador: ______________________  Versão/commit: ______________________

## 1. Pré-requisitos

- [ ] Servidor SIP por UDP (recomendado: Asterisk PJSIP ou FreeSWITCH em LAN/VPN) com **dois ramais** (1001 e 1002) e,
      idealmente, **dois servidores ou domínios** (para multi-conta).
- [ ] Máquina de teste com `sounddevice` funcional. Rodar antes: `python -m softphone.tools.audio_selftest`.
- [ ] Fone de ouvido (sem cancelamento de eco): evita o retorno do alto-falante no microfone.
- [ ] Firewall liberando UDP 40000-40199 (RTP) e a porta SIP da conta.
- [ ] `--sip-trace` ligado em TODOS os cenários e o log guardado (`--sip-trace-file caso-XX.log`).
- [ ] `--home` apontando para um diretório de teste (nunca o diretório de uso diário):
      `python -m softphone --home /tmp/softphone-interop --sip-trace --sip-trace-file /tmp/interop-caso.log`
- [ ] Ambiente de teste do chaveiro: anote onde as senhas ficaram (Configurações mostra "arquivo 0600" ou "chaveiro").

Exemplo mínimo de Asterisk (ponto de partida; ajuste ao seu ambiente):

```
; pjsip.conf
[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060

[1001]
type=endpoint
context=from-internal
disallow=all
allow=ulaw,alaw
auth=1001
aors=1001
direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes
[1001]
type=auth
auth_type=userpass
username=1001
password=TROCAR
[1001]
type=aor
max_contacts=2
; repetir para 1002

; extensions.conf (contexto from-internal)
exten => 600,1,Answer()
 same => n,Echo()           ; teste de eco
exten => 601,1,Answer()
 same => n,Playback(demo-congrats)
exten => _100X,1,Dial(PJSIP/${EXTEN},30)
```

Dados do ambiente: servidor A ______________ domínio ______________  servidor B ______________ domínio ______________

## 2. Casos

Marque OK / FALHOU, anote a hora de início e fim e o nome do arquivo de trace de cada caso.

### 2.1 Registro

| ID | Caso | Passos | Esperado | Resultado | Início/fim | Observações / trace |
|---|---|---|---|---|---|---|
| R-01 | Registro com digest | Conta 1001 correta, registrar | `REGISTER` -> 401 -> `REGISTER` autenticado -> 200; chip verde; trace com `response="***"` | [ ] OK  [ ] FALHOU | | |
| R-02 | Senha errada | Senha incorreta | `FAILED("credenciais inválidas")` sem laço de reenvio; chip vermelho | [ ] OK  [ ] FALHOU | | |
| R-03 | Renovação | Aguardar 80% do `expires` (usar `expires=60`) | Novo REGISTER antes de expirar; ramal continua registrado no servidor | [ ] OK  [ ] FALHOU | | |
| R-04 | Cancelar registro | Menu Contas > "Cancelar registro" | REGISTER `expires=0`; servidor mostra o ramal off-line | [ ] OK  [ ] FALHOU | | |
| R-07 | Registro único | Duas contas; "Registrar apenas uma conta por vez" marcado (padrão); iniciar o app; clicar no chip da outra conta | Ao iniciar só a conta ativa envia `REGISTER`; o clique registra a escolhida (vira a conta padrão) e a anterior recebe `REGISTER` `expires=0`; chamada em andamento na anterior continua | [ ] OK  [ ] FALHOU | | |
| R-05 | Servidor fora do ar | Parar o servidor | `FAILED` em até 64 x T1 com mensagem; recuperação automática com backoff ao voltar | [ ] OK  [ ] FALHOU | | |
| R-06 | Porta fixa em uso | `local_port` já ocupada | Conta em `FAILED("porta em uso")`; outras contas não são afetadas | [ ] OK  [ ] FALHOU | | |

### 2.2 Chamadas simples

| ID | Caso | Passos | Esperado | Resultado | Início/fim | Observações / trace |
|---|---|---|---|---|---|---|
| C-01 | Saída para eco (600) | Ligar 600 | 100, 180/183, 200, ACK; ouve a própria voz com atraso; BYE local encerra com 200 | [ ] OK  [ ] FALHOU | | |
| C-02 | Saída para ramal 1002 | Ligar 1002 e atender lá | Áudio nos dois sentidos; histórico `out` com duração | [ ] OK  [ ] FALHOU | | |
| C-03 | Entrada | 1002 liga para 1001 | Toque e `IncomingCall`; atender; áudio bidirecional | [ ] OK  [ ] FALHOU | | |
| C-04 | Rejeitar entrada | Rejeitar | 486 (ou 603 conforme Configurações); o chamador vê ocupado; histórico `in/REJECTED_LOCAL` | [ ] OK  [ ] FALHOU | | |
| C-05 | CANCEL | Ligar e desligar antes de atender | CANCEL após o 1xx; 487; sem BYE; sem sessão pendurada | [ ] OK  [ ] FALHOU | | |
| C-06 | Perdida | Chamador desliga antes de atendermos | `missed` no histórico | [ ] OK  [ ] FALHOU | | |
| C-07 | BYE remoto | Remoto desliga | ENDED(REMOTE_HANGUP), a mídia fecha | [ ] OK  [ ] FALHOU | | |
| C-08 | Número inexistente / ocupado | Ligar para um número inexistente | 404 ou 486 mostrado com motivo; ENDED | [ ] OK  [ ] FALHOU | | |
| C-09 | Early media | Ligar para destino que toque `ringback` com 183 + SDP | Ouve o ringback do servidor; ao atender, o áudio é contínuo | [ ] OK  [ ] FALHOU | | |

### 2.3 Múltiplas chamadas e contas

| ID | Caso | Passos | Esperado | Resultado | Início/fim | Observações / trace |
|---|---|---|---|---|---|---|
| M-01 | Espera local | Em chamada, "Espera" | re-INVITE `sendonly`; o servidor reflete; "Retomar" volta `sendrecv`; o áudio retorna na mesma porta | [ ] OK  [ ] FALHOU | | |
| M-02 | Espera remota | O outro lado põe em espera | `remote_hold` exibido; sem envio de mídia; o `200` ao re-INVITE traz `recvonly` | [ ] OK  [ ] FALHOU | | |
| M-03 | Duas chamadas, mesma conta | A conectada; ligar para a segunda | A vai a `HELD` automaticamente; B conectada; **portas RTP diferentes** no trace | [ ] OK  [ ] FALHOU | | |
| M-04 | Alternar | Com A em espera e B ativa, "Retomar" A | B `sendonly`, A `sendrecv`; o áudio muda; só uma chamada ativa | [ ] OK  [ ] FALHOU | | |
| M-05 | Call waiting | Em chamada, uma terceira pessoa liga | O trace mostra `180` (nunca 486); bipe de espera a cada 4 s; os três botões (atender segurando, atender e encerrar, rejeitar) | [ ] OK  [ ] FALHOU | | |
| M-06 | Atender e encerrar | No waiting, "Atender e encerrar a atual" | BYE na atual; 200 na nova | [ ] OK  [ ] FALHOU | | |
| M-07 | Duas contas | Contas em dois servidores/domínios; desmarcar "Registrar apenas uma conta por vez" em Configurações | Registros independentes; `acct=` correto no trace; chamadas de cada conta usam o socket e o Contact da própria conta | [ ] OK  [ ] FALHOU | | |
| M-08 | Conta errada de propósito | Chamar pela conta B (não registrada, no registro único) com A ativa; o log avisa que B não está registrada | O INVITE sai pelo socket de B; A entra em espera | [ ] OK  [ ] FALHOU | | |
| M-09 | Limite | `max_calls=2` e tentar a 3ª | Saída: FAILED com motivo (sem INVITE); entrada: 486 e `missed` (BUSY) | [ ] OK  [ ] FALHOU | | |
| M-10 | Encerrar tudo | Fechar a janela com 2 chamadas e 2 contas | BYE/CANCEL e unREGISTER em cada conta registrada (no registro único, só na ativa); o processo termina em menos de 4 s | [ ] OK  [ ] FALHOU | | |

### 2.4 Áudio

| ID | Caso | Passos | Esperado | Resultado | Início/fim | Observações / trace |
|---|---|---|---|---|---|---|
| A-01 | DTMF | Chamar um IVR (ou monitorar pelo trace do servidor) | Eventos RFC 2833 detectados; dígitos corretos | [ ] OK  [ ] FALHOU | | |
| A-02 | Mudo | Mudo na ativa | O outro lado ouve silêncio; o RTP continua | [ ] OK  [ ] FALHOU | | |
| A-03 | Codec PCMA | Servidor só com `alaw` | Negociado PCMA, áudio inteligível | [ ] OK  [ ] FALHOU | | |
| A-04 | Dispositivo sem 8 kHz | Trocar para um dispositivo que exija 48 kHz | Reamostragem ativa, `LogLine` informa a taxa; áudio OK | [ ] OK  [ ] FALHOU | | |

### 2.5 Robustez

| ID | Caso | Passos | Esperado | Resultado | Início/fim | Observações / trace |
|---|---|---|---|---|---|---|
| X-01 | Perda de rede | Derrubar a rede por 10 s durante a chamada | O app não congela; as chamadas terminam com `NETWORK_ERROR` ou se recuperam, sem exceção na UI | [ ] OK  [ ] FALHOU | | |
| X-02 | Reinício do app | Fechar e abrir | As contas voltam com os mesmos `id`; a senha vem do SecretStore; o histórico mantém `account_id` | [ ] OK  [ ] FALHOU | | |

## 3. Como coletar evidência

1. Rodar com `--sip-trace-file /caminho/caso-XX.log` ou exportar pela janela de log ("Salvar como...").
2. Para cada caso, anotar a hora de início e fim.
3. Se possível, capturar também no servidor para comparar: `pjsip set logger on` (Asterisk) ou `sofia global siptrace on`
   (FreeSWITCH).
4. Não é preciso apagar nada antes de compartilhar: `response` e `cnonce` (e `rspauth`) já saem mascarados. O trace ainda
   contém usuários, números e endereços IP: trate-o como interno.
5. Conferência rápida de que nada vazou: `grep -E 'response="[0-9a-f]{32}"|cnonce="[^*]' caso-XX.log` deve devolver vazio.

## 4. Matriz de falhas comuns

| Sintoma | Hipótese provável | Verificar |
|---|---|---|
| Registro fica em 401 repetido | Senha ou `auth_user` errados, ou `realm` diferente | `Authorization` e `WWW-Authenticate` no trace |
| Registro OK mas não recebe chamadas | NAT ou `Contact` com IP errado | `Contact` enviado e o do servidor; ativar `rewrite_contact`/`rport` |
| Chamada toca e fica muda | RTP bloqueado ou `c=`/porta errada | `c=` e `m=` do SDP, firewall, `rtp_symmetric` no servidor |
| Áudio de um lado só | NAT/firewall ou `direct_media` | Contadores RTP tx/rx no trace |
| `488 Not Acceptable Here` | Codec | `allow=ulaw,alaw` no servidor |
| Servidor pede SHA-256 | Algoritmo não suportado (só MD5) | `algorithm=` no desafio |
| `403` após registrar | Conta/permissão/ACL | Log do servidor |
| Espera sem efeito (música continua) | Servidor exige `inactive` ou trata `sendonly` diferente | Anotar para a v3 (ver §14 da spec) |
| A UI não abre / `AttributeError ... 'tracer'` ao iniciar sem `--demo` | Defeito D4 conhecido (ver relatório de QA) quando o `sounddevice` não está instalado | Instalar `sounddevice` + `libportaudio2` ou aguardar a correção |

## 5. Repetição sem janela (opcional)

Se `softphone/tools/interop_cli.py` existir (spec §10.5):

```
python -m softphone.tools.interop_cli --home DIR --account acc-id --call 600 --seconds 10 [--wav arquivo.wav]
```

Registra, liga, espera e imprime um relatório (estados por conta, chamadas, contadores RTP, backend de áudio). Saída 0 (OK) ou
1 (falha). Útil para repetir R-01, C-01 e M-0x em sequência.

## 6. Conclusão

Resumo dos casos: ___ OK / ___ FALHOU / ___ não executados.

Defeitos encontrados (ID do caso, sintoma, trace): ____________________________________________________________

Assinatura: ______________________  Data: ____/____/______
