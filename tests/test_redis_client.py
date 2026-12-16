from autods_mcp_server.redis_client import create_redis
from autods_mcp_server.settings import Settings

_REQUIRED = {
    "COGNITO_USER_POOL_ID": "local_pool_id",
    "COGNITO_DOMAIN": "autods.auth.us-west-2.amazoncognito.com",
    "COGNITO_PUBLIC_CLIENT_ID": "public-client",
    "ALLOWED_COGNITO_CLIENT_IDS": ["public-client"],
}


def _kwargs(**env: str) -> dict:
    client = create_redis(Settings(MCP_ENV="local", **_REQUIRED, **env))
    assert client is not None
    return client.connection_pool.connection_kwargs


def test_acl_user_from_env_is_used_with_a_tls_url() -> None:
    kwargs = _kwargs(
        REDIS_URL="rediss://cache.example:6379/5?ssl_check_hostname=false",
        REDIS_USER="app_autods_mcp",
        REDIS_PASSWORD="s3cret",
    )

    assert (kwargs["username"], kwargs["password"], kwargs["db"]) == ("app_autods_mcp", "s3cret", 5)
    assert kwargs["ssl_check_hostname"] is False


def test_credentials_in_the_url_win_and_no_user_means_no_auth() -> None:
    in_url = _kwargs(REDIS_URL="redis://u:pw@cache.example:6379/5", REDIS_USER="other", REDIS_PASSWORD="x")
    no_user = _kwargs(REDIS_URL="redis://cache.example:6379/5")

    assert (in_url["username"], in_url["password"]) == ("u", "pw")
    assert no_user.get("username") is None and no_user.get("password") is None
