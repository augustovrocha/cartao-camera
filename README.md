# cartao-camera

**O cartão de memória da sua câmera Imou/Dahua como uma unidade de rede no Windows.** Sem app, sem nuvem, sem assinatura.

Abra o Explorer, entre em `K:\2026-12-14\Movimento\` e dê dois cliques num trecho. O vídeo vem direto da câmera, pela sua rede, e abre no VLC.

```
K:\
├── 2026-12-13\
└── 2026-12-14\
    ├── Movimento\                          só os trechos com movimento
    │   ├── 00.04.32 a 00.05.11.m2ts
    │   └── 14.18.45 a 14.19.24.m2ts
    ├── 00h\  01h\  …  23h\                 tudo, por hora
    │   ├── 14.17.04 a 14.18.45.m2ts
    │   └── 14.18.45 a 14.19.24 (movimento).m2ts
```

> *English summary:* browse and download the SD-card recordings of an Imou (Dahua) camera as a Windows network drive, locally over your LAN, with no vendor app or cloud. Pure Python standard library: a small client for Dahua's DVRIP protocol (port 37777) lists the recordings, RTSP pulls each file at 2× speed, a built-in muxer turns the RTP stream into MPEG-TS, and a tiny read-only WebDAV server shows it all to Windows Explorer.

## Por que existe

As câmeras Imou gravam no cartão, mas o app só deixa baixar as gravações no plano pago. Programas da Dahua, como o SmartPSS Lite, recusam câmeras Imou com "Offline (Not Supported)". Só que a recusa é do programa: **a câmera fala os protocolos da Dahua normalmente**. Este projeto conversa direto com ela.

## Como funciona

1. **Lista:** login na porta **37777** (protocolo DVRIP da Dahua, com desafio e resposta em MD5; a senha não trafega aberta) e busca com `mediaFileFind`. A câmera grava o dia inteiro em trechos de 1 a 5 min e marca os que têm movimento.
2. **Vídeo:** o RTSP da câmera (porta 554) aceita o **caminho de um arquivo do cartão** no lugar do ao vivo. Com o cabeçalho `Speed: 2.0`, ela manda em dobro da velocidade sem perder quadros. Acima de 2× ela começa a pular quadros.
3. **Conversão:** a câmera entrega pacotes RTP, não um arquivo. O `tsmux.py` remonta H.265 ou H.264 + áudio AAC e empacota em **MPEG-TS** (`.m2ts`). Não precisa de ffmpeg.
4. **Unidade de rede:** o `servidor.py` é um servidor **WebDAV** só de leitura, escutando só no próprio PC (`127.0.0.1` e `::1`). O Windows monta como unidade. As pastas são montadas na hora a partir da lista da câmera, e cada arquivo é convertido quando você abre. A segunda abertura sai do cache.

Tudo com a **biblioteca padrão do Python**: nada para instalar.

## Requisitos

- Windows 10/11 (o serviço **WebClient** vem com o Windows) e **Python 3.11+**
- Câmera Imou/Dahua **na mesma rede** que o PC e **com cartão de memória**
- **VLC** para assistir (os arquivos são MPEG-TS com H.265 ou H.264)

Testado com uma **Imou IPC-TA42-B** (firmware 2.800, nov/2023). Outras Imou/Dahua devem funcionar se o `explorar.py info` passar. Se testar em outro modelo, conte numa issue.

## Instalação

1. Baixe o projeto e copie `camera.exemplo.json` para `camera.json`:
   ```json
   { "host": "192.168.1.50", "usuario": "admin", "senha": "ABC12345" }
   ```
   Nas câmeras Imou, a senha é a **chave de acesso** (*safety code*) da etiqueta da câmera. O app Imou também mostra.
2. Teste a compatibilidade:
   ```
   python explorar.py info
   ```
   Se aparecerem o modelo e o cartão, está tudo certo.
3. Suba o servidor e monte a unidade:
   ```
   python servidor.py
   net use K: http://localhost:8737/ /persistent:yes
   ```
4. Associe a extensão **`.m2ts` ao VLC**: botão direito › Abrir com › Escolher outro aplicativo › VLC › Sempre.

**Para ligar com o Windows:** crie um atalho na pasta Inicializar (`Win+R` › `shell:startup`) apontando para `pythonw.exe "C:\caminho\servidor.py"`. O `pythonw` roda sem janela.

### Linha de comando

```
python explorar.py info                          modelo, firmware, cartão e codec
python explorar.py lista 2026-12-14 --mov        trechos com movimento do dia
python explorar.py baixar "<caminho .dav>" x.m2ts   baixa um trecho avulso
```

Todos aceitam `--config caminho\camera.json`, ou a variável de ambiente `CARTAO_CAMERA_CONFIG`.

## Pegadinhas (aprendidas na prática)

- **Limite de 50 MB do Windows.** O WebClient recusa arquivos maiores que 50 MB numa unidade WebDAV, e trechos longos de dia passam disso. Para subir o limite, rode como administrador:
  ```powershell
  Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\WebClient\Parameters' FileSizeLimitInBytes -Type DWord -Value 4294967295
  Restart-Service WebClient -Force
  ```
  Depois de reiniciar o serviço, remonte a unidade.
- **Primeira abertura lenta.** O Windows baixa o arquivo inteiro antes de entregar ao player. Como a câmera manda no máximo a 2×, um trecho de 1 min leva ~30 s na primeira vez. Depois sai do cache (`%LOCALAPPDATA%\cartao-camera\cache`).
- **Use `.m2ts`, não `.ts`.** No Windows, `.ts` costuma estar associado ao TypeScript.
- ⚠️ **Não mude a codificação da câmera pelo ONVIF.** O ONVIF antigo (Media1) só sabe descrever H.264, então mostra "H264" mesmo quando a câmera grava em H.265. Reaplicar essa configuração **troca a câmera para H.264 de verdade**, e as gravações passam a ocupar mais espaço. A configuração real aparece no `explorar.py info`.
- **O tamanho do arquivo é anunciado antes de existir.** O WebDAV exige isso. O servidor anuncia o tamanho original + 10% e completa o `.m2ts` com pacotes nulos (PID 0x1FFF), que os players ignoram.
- **A senha fica em `camera.json`**, que o `.gitignore` já deixa de fora. Não publique esse arquivo.

## Segurança

- O servidor escuta **só no próprio PC**. Ninguém mais na rede acessa a unidade.
- É **só leitura**: nada no cartão é apagado ou alterado.
- Use apenas com câmeras que são suas.

## Créditos

O login DVRIP foi reimplementado a partir do estudo do [DahuaConsole](https://github.com/mcw0/DahuaConsole) (mcw0). A pesquisa do protocolo P2P da Dahua no [dh-p2p](https://github.com/khoanguyen-3fc/dh-p2p) e o [OpenDahua](https://github.com/Tijn0/OpenDahua) ajudaram a entender o caminho. Obrigado a quem abriu esses protocolos antes.

Projeto independente, sem ligação com a Imou ou a Dahua. "Imou" e "Dahua" são marcas dos respectivos donos e aparecem aqui só para indicar compatibilidade.

## Licença

[MIT](LICENSE)
