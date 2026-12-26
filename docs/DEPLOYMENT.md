# Implantação em servidor Linux

Requisitos: Docker com Compose v2, domínio apontando para o servidor, portas 80 e 443 abertas e disco para os vídeos.

## 1. Configurar

Copie o projeto, crie o `.env` (veja o README) e ajuste:

```ini
APP_ENV=production
APP_BASE_URL=https://reels.seudominio.com
SERVER_NAME=reels.seudominio.com
```

Proteja o arquivo: `chmod 600 .env`. Guarde uma cópia da `TOKEN_ENCRYPTION_KEY` fora do servidor.

## 2. Certificado

O nginx lê `deploy/nginx/certs/fullchain.pem` e `privkey.pem`. Primeira emissão, com a porta 80 livre:

```bash
sudo certbot certonly --standalone -d reels.seudominio.com
sudo cp -L /etc/letsencrypt/live/reels.seudominio.com/{fullchain,privkey}.pem deploy/nginx/certs/
```

Para renovar sem parar o nginx, troque o método para `--webroot -w $PWD/deploy/nginx/acme` e use um *deploy hook* que copie os dois arquivos e rode `docker compose --profile production exec nginx nginx -s reload`.

## 3. Subir

```bash
docker compose --profile production up -d --build
docker compose exec web python -m scripts.create_admin admin
docker compose --profile production ps
```

`db`, `web`, `scheduler` e `nginx` devem aparecer como *healthy*; `migrate` termina com código 0.

## Atualizar

```bash
docker compose exec -T db pg_dump -U reels -Fc reels > backup.dump
docker compose --profile production up -d --build
```

Se a migration falhar, web e scheduler não sobem com o código novo. O scheduler tem 90 s para terminar o passo em andamento.

## Backup

```bash
docker compose exec -T db pg_dump -U reels -Fc reels > banco-$(date +%F).dump
docker run --rm -v reel-scheduler_storage:/dados:ro -v "$PWD":/saida alpine tar czf /saida/videos-$(date +%F).tgz -C /dados .
```

Restaurar o banco, com web e scheduler parados:

```bash
docker compose stop web scheduler
docker compose exec -T db pg_restore -U reels -d reels --clean --if-exists < banco.dump
docker compose start web scheduler
```

Restaurar um banco antigo faz voltar à fila o que foi publicado depois do backup. Revise a fila **antes** de iniciar o scheduler.

`docker compose down` preserva os dados; `down -v` **apaga** banco e vídeos.

## Logs

```bash
docker compose logs -f scheduler
```

JSON, uma linha por evento, com rotação de 5 arquivos de 10 MB.

## Proxy próprio

Sem o perfil `production`, a aplicação atende em `127.0.0.1:8000`. O seu proxy precisa **substituir** `X-Forwarded-For` pelo IP do cliente, enviar `X-Forwarded-Proto` e `Host`, e aceitar corpos de 310 MB.

## Rotacionar a chave de cifragem

Defina `TOKEN_ENCRYPTION_KEY=nova,antiga` e reinicie. Depois de reconectar a conta ou da próxima renovação do token, remova a antiga.
