from .enums import ErrorMessageCodes


class ApplicationError(Exception):
    def __init__(
        self,
        msg: str,
        error_code: ErrorMessageCodes,
        status_code: int,
        errors: list[dict] | None = None,
    ) -> None:
        self.msg = msg
        self.error_code = error_code
        self.status_code = status_code
        self.errors = errors


class BadRequestError(ApplicationError):
    def __init__(self, msg: str, errors: list[dict] | None = None) -> None:
        super().__init__(
            msg, error_code=ErrorMessageCodes.BAD_REQUEST, status_code=400, errors=errors
        )


class NotFoundError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.NOT_FOUND, status_code=404)


class AlreadyExistsError(ApplicationError):
    def __init__(self, msg: str, errors: list[dict] | None = None) -> None:
        super().__init__(
            msg, error_code=ErrorMessageCodes.ALREADY_EXIST, status_code=409, errors=errors
        )


class UnAuthorizedError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.NOT_AUTHORIZED, status_code=401)


class UnAuthenticatedError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.NOT_AUTHENTICATED, status_code=403)


class TokenError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.SERVER_ERROR, status_code=500)


class TokenBackendError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.SERVER_ERROR, status_code=500)


class InvitationTokenExpiredError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.TOKEN_EXPIRED, status_code=498)


class EmailVerificationLinkExpiredError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.TOKEN_EXPIRED, status_code=410)


class EmailNotVerifiedError(ApplicationError):
    def __init__(self, msg: str) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.EMAIL_NOT_VERIFIED, status_code=403)


class TooManyRequestsError(ApplicationError):
    def __init__(
        self,
        msg: str,
        retry_after: int | None = None,
        error_code: ErrorMessageCodes = ErrorMessageCodes.TOO_MANY_REQUESTS,
    ) -> None:
        errors = [{"retryAfter": retry_after}] if retry_after is not None else None
        super().__init__(msg, error_code=error_code, status_code=429, errors=errors)


class EmailProviderError(ApplicationError):
    def __init__(self, msg: str, retryable: bool = False) -> None:
        super().__init__(msg, error_code=ErrorMessageCodes.SERVER_ERROR, status_code=500)
        self.retryable = retryable
