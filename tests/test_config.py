import pytest

from app.config import Settings


def make_settings(**overrides) -> Settings:
    values = {
        "postgres_host": "127.0.0.1",
        "postgres_port": 5433,
        "postgres_user": "phoenix_service_user",
        "postgres_password": "test-password",
        "postgres_db": "phoenix_service_db",
        "test_postgres_db": "phoenix_service_test_db",
    }

    values.update(overrides)

    return Settings(
        _env_file=None,
        **values,
    )


def test_main_database_url():
    settings = make_settings()

    url = settings.get_database_url()

    assert url.database == "phoenix_service_db"
    assert url.port == 5433
    assert url.drivername == "postgresql+asyncpg"


def test_test_database_url():
    settings = make_settings()

    url = settings.get_database_url(testing=True)

    assert url.database == "phoenix_service_test_db"


def test_databases_must_be_different():
    with pytest.raises(
        ValueError,
        match="must be different",
    ):
        make_settings(
            postgres_db="phoenix_service_test_db"
        )


def test_invalid_test_database_name():
    with pytest.raises(
        ValueError,
        match="must end",
    ):
        make_settings(
            test_postgres_db="invalid_database"
        )


def test_database_password_with_special_characters():
    password = "test@password:/123%"

    settings = make_settings(
        postgres_password=password
    )

    url = settings.get_database_url()

    assert url.password == password