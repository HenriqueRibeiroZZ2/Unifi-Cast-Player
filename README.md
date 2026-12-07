# Unifi Cast Player

Front-end próprio para controlar o que toca no UniFi Display Cast (UC-Cast), sem dar acesso
do parceiro ao painel UniFi Connect.

## Como funciona

A UniFi não publica uma API oficial do UniFi Connect para mídia, playlists ou telas.
Por isso a integração não manda arquivos para o Cast. O Cast abre **uma página nossa** em
**Web Mode** e essa página toca o conteúdo.

```
[Painel admin (parceiro)] --salva--> [Backend / storage]  (playlist + arquivos)
                                            ^
                                            | busca a playlist (polling ou realtime)
[UC-Cast em Web Mode] --abre URL--> [player/index.html]
```

1. No UniFi Connect (feito uma vez, por nós): selecione o Cast → modo **Web** → URL do player,
   por exemplo `https://player.seudominio.com/?screen=loja-01`.
2. O parceiro usa o nosso painel (`admin/`) para subir imagens e vídeos e montar a playlist da tela.
3. O player lê a playlist a cada 30 s e troca o conteúdo sozinho. Não é preciso mexer no UniFi de novo.

## Estrutura

- `player/index.html`: player que roda no Cast. Aceita imagens (com `duration` em segundos) e vídeos (MP4).
- `player/playlist.json`: playlist de exemplo. Será trocada por um endpoint do backend.
- `admin/`: painel do parceiro (a fazer).
- `docs/`: anotações técnicas.

Parâmetros da URL do player:
- `screen`: id da tela (cada Cast pode ter a sua playlist).
- `playlist`: URL do JSON da playlist (padrão: `playlist.json`).

## Testar localmente

```bash
python3 server.py
# Painel: http://<ip>:8080/admin/   -> envia foto/vídeo
# Player: http://<ip>:8080/player/  -> URL que vai no Web Mode do Cast
```

`server.py` usa só a biblioteca padrão. O upload grava em `player/media/` e atualiza
`player/playlist.json`. O player busca mudanças a cada 5 s (`?poll=<ms>` muda esse tempo).

MKV, MOV, WEBM, AVI e M4V são convertidos para MP4 (H.264/AAC) com `ffmpeg` no envio.
Se o vídeo já for H.264/AAC, só o container é trocado (rápido). Caso contrário, há reencode (mais lento).

Para testar no Cast, a URL precisa ser alcançável pelo dispositivo: um IP da rede local
(`http://<ip-do-mac>:8080`) ou um deploy com HTTPS.

## Pontos de atenção

- Confirme que o modelo e a versão do UniFi Connect têm **Web Mode** (o Cast Pro tem).
- Vídeo: use MP4 H.264. O autoplay só funciona com o vídeo **mudo** (`muted`).
- Use HTTPS e URLs públicas ou assinadas para as mídias (ex.: Supabase Storage ou S3).
- Em produção, troque o polling por realtime (Supabase Realtime ou WebSocket) se a atualização precisar ser imediata.
- Alternativa não oficial: usar a API interna do console UniFi (a mesma do painel), descoberta por engenharia reversa.
  Ela é frágil e pode quebrar a cada atualização, então não é recomendada.
