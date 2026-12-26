# Reel Scheduler

Painel web privado para agendar e publicar Reels em uma conta profissional do Instagram, pela API oficial da Meta. Você envia os vídeos, escreve as legendas e define os horários; um processo no servidor publica, mesmo com o seu computador desligado.

**O que faz:** biblioteca de vídeos com validação, fila reordenável, calendário mensal/semanal/diário, publicação automática com proteção contra duplicidade, histórico com eventos e erros, reprocessamento e indicadores de saúde.

**Limites desta versão:** um usuário, uma conta do Instagram, apenas Reels.

## Arquitetura

```
navegador ── nginx (HTTPS) ── web (FastAPI) ──┐
                 ▲                            ├── PostgreSQL (fonte oficial)
Meta baixa ──────┘          scheduler_worker ─┘
o vídeo                            └── graph.instagram.com
```

Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Outros documentos: [banco](docs/DATABASE.md), [Instagram](docs/INSTAGRAM_INTEGRATION.md), [implantação](docs/DEPLOYMENT.md) e [API](docs/API.md).

## Requisitos

- Com Docker: Docker Engine com Compose v2. Nada mais.
- Sem Docker: Python 3.12+, FFmpeg (com `ffprobe`) no PATH e PostgreSQL 16+.
- Para publicar: conta profissional do Instagram, app registrado na Meta e **endereço HTTPS público** (ou armazenamento S3).

## Início rápido com Docker

```bash
cp .env.example .env
```

Preencha no `.env`:

| Variável | Como gerar |
| --- | --- |
| `APP_SECRET_KEY` | `openssl rand -base64 48` |
| `TOKEN_ENCRYPTION_KEY` | `openssl rand -base64 32 \| tr '+/' '-_'` |
| `POSTGRES_PASSWORD` | `openssl rand -hex 24` |

```bash
docker compose up -d --build
docker compose exec web python -m scripts.create_admin admin
```

Abra http://localhost:8000. As migrations rodam no serviço `migrate` antes de o web e o scheduler subirem.

## Execução local sem Docker

**Uso no dia a dia (Windows, ambiente já instalado):** dê dois cliques em `iniciar.bat`. Ele liga o banco, o painel e o scheduler e abre o navegador; no primeiro uso, pede a senha do usuário `admin`. Fechar a janela desliga tudo. Os logs ficam em `.devdata/logs`.

### Instalação e execução manual

No Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
python -m scripts.init_env
```

`init_env` cria o `.env` com chaves novas e não altera um que já exista. No Linux, ative com `source .venv/bin/activate`.

**PostgreSQL:** aponte `DATABASE_URL` para o seu servidor ou use o PostgreSQL 16 embarcado, só para desenvolvimento:

```powershell
python -m scripts.dev_postgres start
```

Ele fica em `.devdata/postgres`. Coloque no `.env`: `DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:54329/reels`

```powershell
alembic upgrade head
python -m scripts.create_admin admin
uvicorn app.main:app --port 8000
```

Em outro terminal, **o scheduler** (sem ele nada é publicado):

```powershell
python -m app.scheduler.worker
```

`--once` executa um único ciclo; `--health` informa se há worker ativo nesta máquina.

## Configuração

Todas as variáveis estão comentadas em [.env.example](.env.example). Fuso horário, limite de upload e intervalo do scheduler também podem ser alterados na tela de Configurações, que prevalece sobre o `.env`.

- **Armazenamento local** (`STORAGE_TYPE=local`): arquivos em `STORAGE_PATH`. A Meta baixa por um link assinado e temporário em `APP_BASE_URL`, que precisa ser HTTPS público.
- **S3** (`STORAGE_TYPE=s3`): preencha `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY` e `S3_SECRET_KEY`; `S3_ENDPOINT` para serviços compatíveis (R2, MinIO). O bucket pode ser privado.

Trocar o tipo de armazenamento não move os arquivos existentes.

## Conectar o Instagram

Passo a passo em [docs/INSTAGRAM_INTEGRATION.md](docs/INSTAGRAM_INTEGRATION.md). Resumo: registre o app na Meta, cadastre `https://SEU-DOMINIO/instagram/callback`, preencha `INSTAGRAM_APP_ID` e `INSTAGRAM_APP_SECRET` e clique em **Conectar conta** nas Configurações.

Primeira publicação controlada:

```bash
python -m scripts.instagram_check
python -m scripts.instagram_check --publish ID_DO_VIDEO --caption "Teste"
```

O primeiro comando só verifica. O segundo publica de verdade, depois que você digita `PUBLICAR`.

## Testes

```bash
pytest
```

Usa PostgreSQL e FFmpeg reais e uma Meta simulada: **nenhum teste publica no Instagram**. Sem configuração, sobe um PostgreSQL temporário próprio. Para usar outro servidor, defina `TEST_DATABASE_URL` com um banco descartável, pois **ele é apagado**. As pastas `tests/unit`, `tests/integration` e `tests/e2e` podem rodar em paralelo, cada uma em um processo.

## Solução de problemas

| Sintoma | O que verificar |
| --- | --- |
| Nada é publicado | Dashboard, Saúde do sistema: o scheduler precisa estar "Em execução" |
| "A Meta só baixa vídeos por HTTPS" | `APP_BASE_URL` com domínio HTTPS público, ou S3 |
| "A Meta não conseguiu baixar o vídeo" | Firewall, certificado válido (não autoassinado) e DNS |
| O Reel sai minutos depois do horário | Normal: a Meta processa o vídeo antes, e a consulta é feita uma vez por minuto |
| Fica em "Publicando" | A resposta da Meta se perdeu. O sistema consulta até confirmar; não crie outra publicação |
| "Token expirou" | Configurações, Reconectar conta; depois reprocesse o que falhou |
| "TOKEN_ENCRYPTION_KEY mudou" | Restaure a chave anterior ou reconecte a conta |
| "Invalid host header" | Acesse pelo domínio de `APP_BASE_URL` |
| Erro 413 no upload | Limite nas Configurações e `client_max_body_size` do nginx |
| Esqueci a senha | Rode `python -m scripts.create_admin` de novo; encerra as sessões abertas |
