# pyright: basic

from fastapi import FastAPI


def test_create_app_returns_fastapi_application() -> None:
    from app.api.main import create_app

    app = create_app()

    assert isinstance(app, FastAPI)
    assert app.title == "文档处理办公 Agent API"
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url == "/api/v1/openapi.json"


def test_security_disabled_test_app_retains_interactive_docs() -> None:
    from app.api.main import create_app

    app = create_app(enable_local_security=False)

    assert app.docs_url == "/docs"
    assert app.redoc_url == "/redoc"
