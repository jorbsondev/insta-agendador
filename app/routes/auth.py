import logging

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import User
from app.routes.common import back, render
from app.utils.security import client_key, login_limiter, verify_csrf, verify_password

router = APIRouter(dependencies=[Depends(verify_csrf)])
logger = logging.getLogger(__name__)


@router.get("/login")
def login_page(request: Request, next: str = "/", db: Session = Depends(get_db)):
    has_user = db.scalar(select(User.id)) is not None
    return render(request, db, "login.html", next=next, has_user=has_user)


@router.post("/login")
def login(request: Request, username: str = Form("", max_length=50), password: str = Form("", max_length=200),
          next: str = Form("/"), db: Session = Depends(get_db)):
    login_limiter.check(client_key(request))
    user = db.scalar(select(User).where(User.username == username.strip()))
    if not verify_password(user.password_hash if user else None, password) or not user:
        logger.warning("Tentativa de login recusada", extra={"ip": client_key(request)})
        return render(request, db, "login.html", 401, next=next, has_user=True, username=username,
                      error="Usuário ou senha incorretos.")
    request.session.clear()  # impede fixação de sessão e renova o CSRF
    request.session.update(user_id=str(user.id), session_version=user.session_version)
    return back(next, "/")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return back(None, "/login")
