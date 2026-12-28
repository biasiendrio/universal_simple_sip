# Documentação técnica

## Interface e registro

- **Registro único** (`AppSettings.single_registration`, padrão `true`; Configurações > "Registrar apenas uma conta por vez"):
  só a conta ativa (`default_account_id`, se habilitada; senão a primeira habilitada) envia `REGISTER`. Clicar (ou
  Enter/Espaço) no chip de outra conta na barra de status chama `register(id)`: as demais recebem `expires=0`,
  `default_account_id` passa a ser a escolhida (gravada no `config.json`) e ela registra. Clicar na conta já registrada
  não faz nada. Chamadas em andamento nas contas desregistradas continuam (o socket não fecha). Ligações "Automática"
  usam a conta ativa; escolher outra conta no discador continua permitido (o log avisa que ela não está registrada).
  Com a opção desmarcada, todas as contas habilitadas registram, como antes.
- A barra de menu é própria (Arquivo, Contas, Ferramentas; atalhos Alt+A/C/F e F10) com a logo à direita. O menu
  Contas tem "Gerenciar contas...", "Registrar conta ativa" e "Cancelar registro". Os chips não têm mais menu.
- Histórico e Contatos: "Copiar número" (botão, Ctrl+C na lista e, no histórico, menu do botão direito).

## Instalação do áudio real

```
pip install -r requirements-optional.txt     # sounddevice, keyring
sudo apt install libportaudio2               # biblioteca do sistema exigida pelo sounddevice
```

Validação manual antes de ligar (use fone de ouvido, não há cancelamento de eco):

```
python -m softphone.tools.audio_selftest --list
python -m softphone.tools.audio_selftest --seconds 5 [--backend sounddevice] [--input NOME] [--output NOME]
```

## Backends de áudio (`softphone/audio/`)

Formato das sessões: 8000 Hz, mono, s16le, frames de 160 amostras (320 bytes).

| Backend | Uso |
|---|---|
| `sounddevice` | Preferido. Import tardio; se faltar o pacote ou o PortAudio, fica indisponível com `unavailable_reason`. Dispositivos identificados pelo nome. Tenta 8 kHz mono, depois a taxa nativa (com reamostragem) e 2 canais (com mixagem). Fila de reprodução de no máximo 5 frames (100 ms). |
| `subprocess` | Reserva: `parec`/`paplay` (PulseAudio/PipeWire) ou `arecord`/`aplay` (ALSA). Latência maior. |
| `null` | Silêncio e descarte. Último recurso e padrão dos testes. |
| `loopback`, `wav` | Só para testes (o que se escreve volta como captura; captura/gravação de WAV 8 kHz). |

`audio.factory.create_backend("auto")` escolhe `sounddevice`, depois `subprocess`, depois `null`, sem exceção
quando algo falta; cada recusa vai para o log com o motivo. Um nome explícito indisponível segue a mesma
ordem a partir dele. `get_active_audio_backend()` informa o efetivo. Só a chamada ativa abre o dispositivo.
Toques (`ring`, `ringback`) são gerados em código (`audio/tones.py`); o bipe de espera é mixado pela mídia.

## Configuração (`config.json`)

- Local: `$SOFTPHONE_HOME` (padrão `~/.config/softphone`). Arquivos: `config.json`, `secrets.json`, banco, `logs/` (só existe o trace em disco com o SIP trace ligado).
- Versão 2; versão maior que 2 falha na carga com mensagem clara. Gravação atômica (arquivo temporário + `os.replace`).
- Validação com `validate_account`/`validate_app_settings` (máximo de chamadas de 1 a 8, padrão 4). `single_registration` (booleano, padrão `true`; ausente no arquivo = `true`).
- A senha nunca vai para o `config.json`: fica em `config.secrets` (`account/<id>/password`, uma por conta).

## Segredos

- Padrão: `secrets.json` em **texto claro**, diretório 0700 e arquivo 0600 (permissões corrigidas na carga).
  Não é criptografado; o aviso aparece na tela da conta.
- Com `keyring` instalado e um chaveiro real (não o backend `fail`/`null`), a senha vai para o chaveiro
  (serviço `softphone-py`). Se o chaveiro falhar ao gravar, cai no arquivo (e `info()` passa a refletir isso).
  `SOFTPHONE_NO_KEYRING=1` força o arquivo.
- A autenticação SIP (digest MD5) trafega sem criptografia em UDP.
