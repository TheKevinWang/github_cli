from website_cli.errors import OperationError


def fail(code: str, message: str, *, unknown: bool = False) -> OperationError:
    return OperationError(
        code,
        message,
        outcome="unknown" if unknown else "not_started",
        exit_code=2 if code == "INVALID_INPUT" else 1,
    )


def adapt_error(error: Exception) -> OperationError:
    if isinstance(error, OperationError):
        return error
    # Browser exceptions can contain typed passwords, rendered mail, URLs and tokens.
    return fail("UI_CHANGED", "Website step failed; inspect the retained browser.", unknown=True)
