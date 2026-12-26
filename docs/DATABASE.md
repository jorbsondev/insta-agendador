# Banco de dados

PostgreSQL 16+. Esquema criado pelo Alembic; datas em `TIMESTAMPTZ`, sempre lidas em UTC e convertidas só na apresentação.

| Tabela | Conteúdo |
| --- | --- |
| `videos` | Arquivos e metadados. `deleted_at` marca exclusão lógica |
| `scheduled_posts` | Agendamentos, estado, reserva e resultado |
| `publication_logs` | Eventos; `metadata` em JSONB, sem credenciais |
| `instagram_accounts` | Conta única, token cifrado |
| `users` | Usuário único do painel |
| `app_settings` | Preferências da tela de Configurações |
| `worker_heartbeats` | Batimento do scheduler |

## Colunas de controle em `scheduled_posts`

| Coluna | Uso |
| --- | --- |
| `idempotency_key` | Impede agendamento duplicado por reenvio |
| `locked_by`, `locked_until` | Reserva do worker |
| `next_action_at` | Próximo passo |
| `attempts` / `retry_count` | Total histórico / tentativas desde a última ação manual |
| `poll_count` | Consultas feitas no estado atual |
| `publish_requested_at` | Quando `media_publish` foi pedido |
| `previous_container_id` | Contêiner anterior a conferir antes de criar outro |

## Estados

| De | Para |
| --- | --- |
| `DRAFT` | `SCHEDULED`, `CANCELLED` |
| `SCHEDULED` | `PROCESSING`, `CANCELLED` |
| `PROCESSING` | `PUBLISHING`, `PUBLISHED`, `RETRY_PENDING`, `FAILED`, `CANCELLED` |
| `PUBLISHING` | `PUBLISHED`, `PROCESSING`, `RETRY_PENDING`, `FAILED` |
| `RETRY_PENDING` | `PROCESSING`, `SCHEDULED`, `CANCELLED` |
| `FAILED` | `RETRY_PENDING`, `SCHEDULED`, `CANCELLED` |
| `PUBLISHED`, `CANCELLED` | Finais |

## Integridade

- Chaves estrangeiras com `RESTRICT`: apagar um vídeo ou uma publicação com histórico é recusado pelo banco.
- Únicos: `container_id`, `published_media_id`, `idempotency_key`; uma linha só em `users` e em `instagram_accounts`.
- Índices: `(status, scheduled_at)`, `scheduled_at`, `published_at`, `next_action_at` (parcial) e `(post_id, created_at)` nos eventos.

## Comandos

```bash
alembic upgrade head
alembic revision --autogenerate -m "descrição"
alembic check
```

Um bloqueio consultivo impede duas migrations simultâneas.
