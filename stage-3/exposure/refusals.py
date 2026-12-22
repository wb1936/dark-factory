"""Answers other than success, raised from wherever a check fails."""


class Refusal(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Invalid(Refusal):
    """The request breaks a rule of its format; the message says which."""

    def __init__(self, message):
        super().__init__(422, "validation_failed", message)


class NotFound(Refusal):
    def __init__(self, what):
        super().__init__(404, "not_found", f"{what} does not exist")
