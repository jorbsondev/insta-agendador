# Arquitetura

## Processos

| Processo | Papel |
| --- | --- |
| `web` | Interface, API interna, upload e entrega assinada dos vídeos. Um processo Uvicorn |
| `scheduler` | Publica o que venceu, acompanha a Meta, renova o token e limpa temporários |
| `db` | PostgreSQL: única fonte de verdade |
| `nginx` | HTTPS e limites, em produção |

## Camadas

`routes` (HTTP) → `services` (regras) → `database` e `integrations/instagram`. Rotas não têm regra de negócio; a integração não conhece o banco.

| Módulo | Responsabilidade |
| --- | --- |
| `services/scheduling_service.py` | Criar, editar, cancelar, reprocessar e reordenar |
| `services/publishing_service.py` | Motor de publicação |
| `services/upload_service.py`, `video_validation_service.py` | Recepção em streaming, FFprobe, miniatura |
| `services/storage_service.py` | Armazenamento local e S3 |
| `services/instagram_service.py` | Conta e ciclo de vida do token |
| `scheduler/` | Relógio (APScheduler), batimento e recuperação |

## Como uma publicação avança

1. A cada ciclo (30 s), o worker reserva uma linha vencida com `FOR UPDATE SKIP LOCKED` e grava `locked_by`, `locked_until` e `PROCESSING`.
2. Consulta o limite diário, cria o contêiner e salva `container_id`.
3. Devolve a reserva e marca `next_action_at` para 60 s depois. Nada fica esperando em memória.
4. Consulta o contêiner com intervalo crescente (até 5 min), por no máximo 30 min.
5. Com `FINISHED`, grava `PUBLISHING`, confirma no banco e **só então** chama `media_publish`.
6. Com o ID da mídia, grava `PUBLISHED`. Link e horário vêm depois, sem afetar o resultado.

Nenhuma transação fica aberta durante chamadas HTTP. Antes de gravar qualquer resultado, o worker bloqueia a linha e confirma que ela ainda é dele e está no estado esperado.

## Por que não duplica

- **Dois workers:** a reserva é exclusiva; o segundo pula a linha bloqueada.
- **Queda antes de `media_publish`:** nada foi publicado; continua do contêiner salvo.
- **Queda ou timeout durante `media_publish`:** a linha está em `PUBLISHING`. O sistema consulta o contêiner:

| Contêiner | Ação |
| --- | --- |
| `PUBLISHED` | Marca publicado e procura a mídia na conta |
| `FINISHED` por 3 min ou mais, em mais de uma consulta | Reenvia o **mesmo** contêiner |
| `EXPIRED` | Não foi publicado (definição da Meta); nova tentativa |
| `ERROR` | Falha |
| Sem resposta | Continua `PUBLISHING` e consulta de novo |

- **Worker lento que perde a reserva:** no pior caso, dois pedidos usam o mesmo contêiner, que gera uma única publicação.
- **Reprocessar após uma falha registrada por engano:** o contêiner anterior é conferido antes de criar outro.
- **Formulário enviado duas vezes:** `idempotency_key` única.

A Meta não documenta como obter a mídia a partir do contêiner. Se a resposta se perdeu, o sistema procura nos Reels recentes um único com a mesma legenda e período; com dúvida, deixa o ID vazio em vez de adivinhar.

## Reinício

Ao iniciar e a cada ciclo, reservas de workers sem batimento há 2 minutos são liberadas, sem mudar o estado. Agendamentos vencidos durante uma parada são publicados com atraso, registrado no evento.

## Segurança

- Argon2id; sessão em cookie assinado, `HttpOnly`, `SameSite=Lax` e `Secure` com HTTPS; troca de senha derruba sessões.
- CSRF em todas as operações de escrita; `state` de uso único no OAuth.
- CSP sem código inline, escape automático do Jinja2, consultas pelo ORM.
- Limite de tentativas em login, upload e conexão (em memória; por isso, um único processo web).
- Token do Instagram cifrado com Fernet, nunca enviado ao navegador; logs sem query string e com mascaramento.
- Upload: extensão, MIME, assinatura, FFprobe com protocolo restrito a arquivo local e nome interno aleatório.
