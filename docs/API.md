# API interna

JSON, com a mesma sessão da interface. Operações de escrita exigem o cabeçalho `X-CSRF-Token` (valor da meta tag `csrf-token`). Fora de produção, o esquema OpenAPI está em `/api/openapi.json`.

| Método e rota | Função |
| --- | --- |
| `GET /api/health` | Saúde dos componentes |
| `GET /api/videos`, `GET /api/videos/{id}` | Biblioteca |
| `POST /api/videos` | Upload |
| `DELETE /api/videos/{id}` | Exclui o arquivo; mantém o histórico |
| `GET /api/posts`, `GET /api/posts/{id}` | Fila e publicação |
| `POST /api/posts` | Agenda, ou cria rascunho sem `scheduled_at` |
| `PUT /api/posts/{id}` | Altera legenda e horário |
| `POST /api/posts/{id}/cancel`, `/retry` | Cancela; reprocessa falha |
| `GET /api/posts/{id}/events` | Eventos |
| `POST /queue/reorder` | `{"ids": [...]}` com todos os agendados, na nova ordem |

**Upload:** o corpo é o próprio arquivo, não `multipart`. Cabeçalhos: `Content-Type: video/mp4` ou `video/quicktime` e `X-Filename` codificado como URL.

**Criar:**

```json
{"video_id": "uuid", "caption": "Texto", "scheduled_at": "2027-01-10T18:30:00-03:00", "idempotency_key": "uuid"}
```

`scheduled_at` precisa trazer o fuso. Repetir a `idempotency_key` devolve a publicação já criada.

**Erros:** `{"detail": "mensagem"}` com 401 (sem sessão), 403 (CSRF), 404, 409 (estado não permite), 413 (arquivo grande), 422 (dado inválido) ou 429 (muitas tentativas).

**Públicas:** `GET /healthz` (processo no ar), `GET /readyz` (banco respondendo) e `GET /media/{id}?expires=&sig=` (link assinado usado pela Meta).
