"""Teste controlado da integração real com o Instagram.

  python -m scripts.instagram_check                        verifica a conexão, sem publicar
  python -m scripts.instagram_check --publish VIDEO_ID --caption "texto"
                                                           publica de verdade, após confirmação digitada
"""

import argparse
import sys
import time
import uuid
from datetime import timedelta

from app.config import get_settings
from app.database.connection import get_session_factory
from app.database.models.scheduled_post import FINAL
from app.integrations.instagram import InstagramClient, publishing
from app.integrations.instagram.exceptions import InstagramError
from app.services import instagram_service, scheduling_service, upload_service
from app.services.errors import ServiceError
from app.utils.datetime_utils import utcnow


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--publish", type=uuid.UUID, metavar="VIDEO_ID")
    parser.add_argument("--caption", default="")
    args = parser.parse_args()
    settings = get_settings()
    with get_session_factory()() as db:
        try:
            with InstagramClient(settings) as client:
                account = instagram_service.verify(db, settings, client)
                cred = instagram_service.get_credentials(db, settings)
                quota = publishing.quota_available(client, cred.token, cred.user_id)
            print(f"Conexão OK: @{account.account_name} ({account.instagram_user_id})")
            print("Limite de publicação:", "disponível" if quota else "ATINGIDO; aguarde")
            if not args.publish:
                return 0
            video = upload_service.get_video(db, args.publish)
            print(f"\nIsto PUBLICARÁ DE VERDADE em @{account.account_name}:\n  vídeo: {video.filename}"
                  f"\n  legenda: {args.caption or '(vazia)'}")
            if input("Digite PUBLICAR para confirmar: ").strip() != "PUBLICAR":
                print("Nada foi publicado.")
                return 1
            post = scheduling_service.create_post(db, video.id, args.caption, utcnow() + timedelta(seconds=5))
        except (ServiceError, InstagramError) as exc:
            print(getattr(exc, "message", None) or exc)
            return 1
        print("Agendado para agora. O scheduler_worker precisa estar em execução. Ctrl+C não cancela.")
        last = None
        while True:
            db.expire_all()
            post = scheduling_service.get_post(db, post.id)
            if post.status != last:
                last = post.status
                print(f"  {last}")
            if post.status in FINAL:
                print(post.permalink or post.last_error or "Concluído.")
                return 0 if post.status == "PUBLISHED" else 1
            db.rollback()
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
