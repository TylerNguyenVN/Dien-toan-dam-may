from functools import lru_cache
from typing import Dict, Optional

from fastapi import Depends, Header, HTTPException, status
from pydantic import BaseModel

from backend.app.config import settings


class User(BaseModel):
    username: str
    role: str  # "DATASET_OWNER" or "ANALYST"
    display_name: str


def _get_configured_users() -> Dict[str, User]:
    return {
        settings.OWNER_API_TOKEN: User(
            username="alice_owner",
            role="DATASET_OWNER",
            display_name="Alice (Dataset Owner)",
        ),
        settings.ANALYST_API_TOKEN: User(
            username="bob_analyst",
            role="ANALYST",
            display_name="Bob (Analyst)",
        ),
    }


DEMO_USERS: Dict[str, User] = _get_configured_users()


@lru_cache(maxsize=4)
def _get_jwk_client(jwks_url: str):
    import jwt

    return jwt.PyJWKClient(jwks_url)


def _verify_oidc_jwt(token: str) -> Optional[User]:
    if not settings.OIDC_JWKS_URL:
        return None
    import jwt

    jwk_client = _get_jwk_client(settings.OIDC_JWKS_URL)
    signing_key = jwk_client.get_signing_key_from_jwt(token)
    decode_kwargs: dict = {
        "algorithms": ["RS256"],
        "options": {"verify_aud": bool(settings.OIDC_AUDIENCE)},
    }
    if settings.OIDC_AUDIENCE:
        decode_kwargs["audience"] = settings.OIDC_AUDIENCE
    if settings.OIDC_ISSUER:
        decode_kwargs["issuer"] = settings.OIDC_ISSUER

    claims = jwt.decode(token, signing_key.key, **decode_kwargs)
    roles = claims.get("roles") or []
    if isinstance(roles, str):
        roles = [roles]
    role = (
        "DATASET_OWNER"
        if any(r in ("Dataset.Owner", "DATASET_OWNER", "Owner") for r in roles)
        else "ANALYST"
    )
    username = (
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("sub")
        or "oidc_user"
    )
    display_name = claims.get("name") or username
    return User(username=username, role=role, display_name=display_name)


def get_current_user(
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
) -> User:
    """
    Validates Bearer token, X-API-Key, or OIDC JWT.
    Strictly rejects missing or invalid credentials with 401 Unauthorized.
    """
    token = None
    if authorization:
        parts = authorization.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1]
        else:
            token = authorization
    elif x_api_key:
        token = x_api_key

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: Missing authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    configured_users = _get_configured_users()
    if token in configured_users:
        return configured_users[token]

    if settings.OIDC_JWKS_URL:
        try:
            oidc_user = _verify_oidc_jwt(token)
            if oidc_user is not None:
                return oidc_user
        except Exception:
            pass

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unauthorized: Invalid authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_dataset_owner(current_user: User = Depends(get_current_user)) -> User:
    """Enforces DATASET_OWNER role. Blocks ANALYST with 403 Forbidden."""
    if current_user.role != "DATASET_OWNER":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Only DATASET_OWNER can upload datasets or execute ingestion jobs.",
        )
    return current_user
