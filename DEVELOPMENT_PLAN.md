# Plano de desenvolvimento: Reel Scheduler

## 1. Ambiente encontrado (26/12/2026)

| Item | Situação |
| --- | --- |
| Diretório | Vazio; o projeto fica na raiz desta pasta (equivale a `reel_scheduler/`) |
| Python | 3.12.10 |
| FFmpeg / FFprobe | 9.0.2 |
| Docker / WSL | **Não instalados** |
| PostgreSQL | Não instalado; em desenvolvimento usamos o PostgreSQL 16.2 real do pacote `pgserver` |
| Disco C: | 95% ocupado (cerca de 15 GB livres) |

## 2. Decisões técnicas

| # | Decisão | Motivo |
| --- | --- | --- |
| D1 | **Instagram API with Instagram Login** (`graph.instagram.com`) | Conecta a conta profissional direto, sem Página do Facebook. Permissões: `instagram_business_basic` e `instagram_business_content_publish`. |
| D2 | O worker avança a publicação em **passos curtos** e grava `next_action_at` | Nada fica preso em `sleep`; após reinício, o banco diz de onde continuar. |
| D3 | `FOR UPDATE SKIP LOCKED` + reserva com validade (`locked_by`, `locked_until`) | Dois workers nunca pegam o mesmo registro; se um morrer, a reserva vence. |
| D4 | Grava `PUBLISHING` **antes** de chamar `media_publish` | Se cair no meio, sabemos que o resultado é incerto e consultamos a Meta. |
| D5 | Resultado incerto nunca cria contêiner novo; só o **mesmo** contêiner pode ser reenviado, e após a Meta dizer que não foi publicado | Um contêiner gera no máximo uma publicação. |
| D6 | Exclusão de vídeo é lógica (`deleted_at`): o arquivo sai, a linha e a miniatura ficam | Preserva o histórico. |
| D7 | Upload por corpo bruto em streaming | Aplica o limite durante a recepção, sem arquivo grande em memória. |
| D8 | Vídeo com `moov` no fim é remontado sem recodificar | A Meta exige `moov` no início e muitos celulares gravam no fim. |
| D9 | Armazenamento local entrega à Meta uma URL assinada e temporária; S3 usa URL pré-assinada | O diretório nunca é exposto. |
| D10 | Tabelas extras: `users`, `app_settings`, `worker_heartbeats` | Login, tela de configurações e estado real do scheduler. |
| D11 | CSS próprio, HTMX, Lucide e fonte servidos localmente | Permite CSP restritiva, sem CDN. |
| D12 | SQLAlchemy síncrono; rotas em threadpool | Mesmo código no web e no worker; carga de um usuário. |
| D13 | Falha de token/conta vai para `FAILED` em vez de esperar | Evita publicar horas depois, de surpresa, ao reconectar. |
| D14 | Cancelar em `PROCESSING` é permitido; em `PUBLISHING`, não | Antes de `media_publish` nada foi ao ar, e a transição é protegida por bloqueio de linha. |

## 3. Máquina de estados

```
DRAFT ──────────► SCHEDULED ──► PROCESSING ──► PUBLISHING ──► PUBLISHED
                      ▲          │  ▲   ▲          │
                      │          │  │   └──────────┤ Meta confirma: não publicado
                      │          ▼  │              │
                      ├──── RETRY_PENDING ◄────────┤ recusa temporária
                      └──────── FAILED ◄───────────┘ recusa definitiva
CANCELLED: a partir de DRAFT, SCHEDULED, PROCESSING, RETRY_PENDING e FAILED
```

## 4. Documentação da Meta consultada em 26/12/2026

Graph API v27.0. Contêiner expira em 24 h; consulta recomendada de uma vez por minuto. Vídeo: MP4/MOV,
H.264/HEVC, 3 s a 15 min, até 300 MB, 23 a 60 fps, largura até 1920 px, até 25 Mbps. Legenda: 2.200 caracteres,
30 hashtags, 20 menções. A documentação diverge sobre o limite diário (50 ou 100), então o sistema consulta
`content_publishing_limit`. Não há mapeamento documentado de contêiner para mídia publicada.

## 5. Andamento

| Etapa | Situação |
| --- | --- |
| 1. Análise e planejamento | Concluída |
| 2. Infraestrutura | Concluída; imagens Docker **ainda não construídas** (sem Docker nesta máquina) |
| 3. Backend | Concluída |
| 4. Interface | Concluída; conferida no navegador em computador e celular |
| 5. Scheduler | Concluída; retomada após parada testada com o processo real |
| 6. Integração Instagram | Implementada e testada com simulação; **falta a primeira publicação real** |
| 7. Testes e finalização | 232 testes passando; `pip-audit` sem vulnerabilidades conhecidas em 26/12/2026 |

## 6. Critérios de aceitação

- [x] A aplicação inicia corretamente
- [x] PostgreSQL funciona (16.2)
- [x] Acesso ao painel com login
- [x] Upload e armazenamento de vídeos
- [x] Criar, editar e cancelar agendamentos
- [x] Fila e calendário
- [x] Scheduler recupera tarefas após reinício
- [x] Publicações duplicadas são impedidas
- [x] Integração oficial com a Meta implementada
- [x] Fluxo de publicação testado (Meta simulada)
- [x] Histórico e erros compreensíveis
- [x] Testes automatizados passam
- [x] Documentação atualizada
- [ ] Execução com Docker Compose: arquivos prontos, falta validar em uma máquina com Docker
- [ ] Primeira publicação real: depende do app na Meta, das credenciais e de um domínio HTTPS

## 7. Pendências do usuário

1. Registrar o app na Meta e preencher `INSTAGRAM_APP_ID` e `INSTAGRAM_APP_SECRET`.
2. Ter um servidor com Docker e domínio HTTPS.
3. Rodar `python -m scripts.instagram_check --publish` para a primeira publicação autorizada.
