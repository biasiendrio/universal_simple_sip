<div align="center">

<img src="logo.png" alt="Universal Simple SIP" width="120">

# Universal Simple SIP

**Softphone SIP leve, com várias contas e várias chamadas, em Python puro.**

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Plataformas](https://img.shields.io/badge/Linux%20%7C%20Windows%20%7C%20macOS-lightgrey)
![Interface](https://img.shields.io/badge/interface-Tkinter-informational)
![Licença](https://img.shields.io/badge/licença-GPL--3.0-blue)
![Versão](https://img.shields.io/badge/versão-1.0.0-green)

</div>

---

## O que é

Um telefone SIP para o desktop, no estilo do MicroSIP, escrito só com a biblioteca padrão do Python
(Tkinter + sockets). Sem servidor próprio, sem dependências pesadas: você cadastra seu ramal e liga.

## Recursos

- **Várias contas**, com registro de uma por vez (ou todas, se preferir)
- **Várias chamadas** ao mesmo tempo: espera, alternância e chamada em espera
- **DTMF**, discador, **histórico** e **contatos**
- Áudio G.711 (PCMA/PCMU) via `sounddevice`, com reserva por `parec`/`paplay`
- **Tema** claro, escuro ou do sistema, com a fonte Ubuntu Mono embutida
- Senhas no **chaveiro do sistema** (ou em arquivo com permissão 0600)
- **SIP trace** com a autenticação mascarada, para depurar (desligado por padrão; só grava arquivo quando ligado)

## Instalação

### Linux (Debian/Ubuntu)

Baixe o `.deb` na página de [Releases](../../releases) e instale:

```bash
sudo apt install ./softphone-sip_1.0.0_all.deb
softphone
```

### Linux (Fedora/RHEL/openSUSE)

Baixe o `.rpm` na página de [Releases](../../releases) e instale. No Fedora ou RHEL 10:

```bash
sudo dnf install ./softphone-sip-1.0.0-1.noarch.rpm
softphone
```

No openSUSE (o pacote não é assinado, daí a opção):

```bash
sudo zypper install --allow-unsigned-rpm ./softphone-sip-1.0.0-1.noarch.rpm
softphone
```

Precisa de Python 3.10+ no sistema: RHEL 9 e openSUSE Leap 15.6 não são atendidos.
Para gerar o `.rpm` você mesmo: `bash packaging/build_rpm.sh` (usa `rpmbuild` ou, na falta dele, o docker).

### Windows

Baixe o `UniversalSimpleSIP.exe` na página de [Releases](../../releases) e abra.
O Windows pode mostrar o aviso do SmartScreen e do firewall (o app usa UDP): é esperado, o executável não é assinado.

### macOS

O `.dmg` não é publicado nas [Releases](../../releases): gere-o num Mac (abaixo). Depois de gerado, abra-o e arraste o app para **Aplicativos**.
Como o app não é assinado pela Apple, na primeira abertura use **clique direito > Abrir** (ou, no Terminal,
`xattr -cr /Applications/UniversalSimpleSIP.app`). O macOS vai pedir permissão para o microfone: aceite.

Para gerar o `.dmg` num Mac, com o Python do [python.org](https://www.python.org/downloads/macos/) instalado:

```bash
bash packaging/build_mac.sh
```

### Pelo código-fonte

Precisa de Python 3.10+ com Tkinter (`sudo apt install python3-tk` no Linux).

```bash
pip install -r requirements-optional.txt   # opcional: sounddevice e keyring
sudo apt install libportaudio2             # Linux: exigido pelo sounddevice
python -m softphone
```

> No Linux use o Python do sistema (`/usr/bin/python3`): o do conda traz um Tk sem Xft e a fonte fica pixelada.

## Primeiros passos

1. Abra **Contas > Gerenciar contas...** e adicione usuário, domínio/servidor e senha.
2. Clique no nome da conta na barra de status para registrá-la.
3. Digite o número no discador e clique em **Ligar**.
4. Em **Ferramentas > Configurações** você escolhe microfone, alto-falante, tema e o máximo de chamadas.

Libere no firewall a faixa **UDP 40000–40199** (áudio RTP).

## Testes

```bash
python -m unittest discover
```

## Escopo

Suporta UDP, autenticação digest MD5 e G.711. **Fora do escopo:** IPv6, TCP, TLS, SRTP, STUN/ICE, SHA-256 no digest e SRV.

## Mais documentação

- [Documentação técnica](docs/TECNICO.md): áudio, configuração e segredos
- [Roteiro de interoperabilidade](docs/INTEROP.md): como validar contra um servidor real

## Licença

[GPL-3.0](LICENSE). As fontes embutidas mantêm as próprias licenças: Ubuntu Mono, [Ubuntu Font Licence 1.0](softphone/ui/assets/fonts/UFL.txt); Inter, [SIL OFL 1.1](softphone/ui/assets/fonts/OFL-Inter.txt); JetBrains Mono, [SIL OFL 1.1](softphone/ui/assets/fonts/OFL-JetBrainsMono.txt).
