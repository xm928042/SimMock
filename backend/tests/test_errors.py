from app.errors import AppError, ErrorCode


def test_apperror_carries_code_and_message():
    e = AppError(ErrorCode.NOT_FOUND, "missing")
    assert e.code == "not_found"
    assert e.status == 404
    assert e.message == "missing"


def test_known_codes_have_distinct_status():
    assert AppError(ErrorCode.UNAUTHORIZED, "x").status == 401
    assert AppError(ErrorCode.FORBIDDEN, "x").status == 403
    assert AppError(ErrorCode.BAD_REQUEST, "x").status == 400
    assert AppError(ErrorCode.CONFLICT, "x").status == 409
