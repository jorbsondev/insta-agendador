class ServiceError(Exception):
    """Erro de regra de negócio, com mensagem pronta para o usuário."""

    status_code = 422


class NotFound(ServiceError):
    status_code = 404


class Conflict(ServiceError):
    status_code = 409


class TooLarge(ServiceError):
    status_code = 413
