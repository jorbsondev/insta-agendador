# Integração com o Instagram

Usa a **Instagram API with Instagram Login**, consultada em 26/12/2026 na versão v27.0. A documentação muda: confira em https://developers.facebook.com/docs/instagram-platform/ antes de atualizar `INSTAGRAM_API_VERSION`.

## 1. Preparar

1. A conta precisa ser profissional (empresa ou criador de conteúdo). Não é necessário ter Página do Facebook.
2. O servidor precisa de domínio com HTTPS válido.
3. Em https://developers.facebook.com/apps, crie um app com o produto **Instagram** e escolha a configuração com **login do Instagram**.
4. Em "Business login settings", cadastre em *OAuth redirect URIs*, exatamente: `https://SEU-DOMINIO/instagram/callback`. A tela de Configurações mostra o endereço certo.
5. Copie o **Instagram App ID** e o **Instagram App Secret** (não são os do app do Facebook) para o `.env` e reinicie o web e o scheduler.
6. Com o app em modo de desenvolvimento, adicione a sua conta como testadora do Instagram e aceite o convite no aplicativo.

Os nomes dos menus da Meta podem mudar.

## 2. Conectar

Em Configurações, clique em **Conectar conta** e autorize. Permissões pedidas: `instagram_business_basic` e `instagram_business_content_publish`.

Alternativa: gere um token no painel do app, defina `INSTAGRAM_ACCESS_TOKEN` (e, opcionalmente, `INSTAGRAM_USER_ID`, para conferência), reinicie e clique em **Usar token do servidor**. Depois de importado, ele pode sair do `.env`.

## 3. Testar

```bash
python -m scripts.instagram_check
```

Em seguida, publique um vídeo com `--publish ID_DO_VIDEO`. O ID aparece no endereço ao clicar em Agendar na biblioteca.

## Endpoints usados

| Operação | Chamada |
| --- | --- |
| Autorização | `GET https://www.instagram.com/oauth/authorize` |
| Troca do código | `POST https://api.instagram.com/oauth/access_token` |
| Token de longa duração | `GET https://graph.instagram.com/access_token` (`ig_exchange_token`) |
| Renovação | `GET https://graph.instagram.com/refresh_access_token` (`ig_refresh_token`) |
| Perfil | `GET /{versão}/me?fields=user_id,username` |
| Limite diário | `GET /{ig-id}/content_publishing_limit` |
| Criar contêiner | `POST /{ig-id}/media` (`media_type=REELS`, `video_url`, `caption`) |
| Situação | `GET /{contêiner}?fields=status_code,status` |
| Publicar | `POST /{ig-id}/media_publish` (`creation_id`) |
| Link | `GET /{mídia}?fields=permalink,...` e `GET /{ig-id}/media` |

## Token

Dura 60 dias. O worker renova quando faltam 15 dias (a cada 6 horas verifica); só tokens com 24 h ou mais podem ser renovados. Se o scheduler ficar parado até o token vencer, é preciso reconectar.

## Requisitos de vídeo aplicados no upload

MP4 ou MOV; H.264 ou HEVC, 4:2:0, progressivo; AAC até 48 kHz e 2 canais; 3 s a 15 min; 23 a 60 fps; largura até 1920 px; até 25 Mbps e 300 MB. `moov` no fim é corrigido sem recodificar. Áudio acima de 128 kbps, também fora da recomendação da Meta, não é bloqueado.

## Erros

| Situação | Comportamento |
| --- | --- |
| Token inválido/expirado, sem permissão, conta desconectada | `FAILED`; reconecte e reprocesse |
| Vídeo incompatível, spam, conta restrita | `FAILED` |
| Falha de download, contêiner expirado, erro temporário | Até 3 tentativas, com espera crescente |
| Limite de requisições ou publicações | Espera 1 h, sem gastar tentativa |
| Resultado desconhecido | Continua `PUBLISHING` até a Meta confirmar |

A documentação da Meta diverge sobre o limite diário (50 ou 100). O sistema usa o valor que a própria API informa.
