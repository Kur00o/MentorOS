from datetime import timedelta
from typing import Any
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import jwt, JWTError
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.security import verify_password, create_access_token, ALGORITHM
from backend.app.auth import schemas
from backend.app.models.user import User

router = APIRouter()
oauth = OAuth()

OAUTH_DISCOVERY_URLS = {
    "google": "https://accounts.google.com/.well-known/openid-configuration",
}

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")


def get_current_user(db: Session = Depends(get_db), token: str = Depends(oauth2_scheme)) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
        token_data = schemas.TokenPayload(sub=user_id)
    except JWTError:
        raise credentials_exception
    
    user = db.query(User).filter(User.id == int(token_data.sub)).first()
    if not user:
        raise credentials_exception
    return user


@router.post("/login", response_model=schemas.Token)
def login(db: Session = Depends(get_db), form_data: OAuth2PasswordRequestForm = Depends()) -> Any:
    """
    OAuth2 compatible token login, get an access token for future requests.
    """
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect email or password"
        )
    elif not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user"
        )
    
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return {
        "access_token": create_access_token(user.id, expires_delta=access_token_expires),
        "token_type": "bearer",
    }


@router.get("/me", response_model=schemas.UserResponse)
def read_user_me(current_user: User = Depends(get_current_user)) -> Any:
    """
    Get current logged in user profile.
    """
    return current_user


def get_oauth_client():
    if not settings.OAUTH_CLIENT_ID or not settings.OAUTH_CLIENT_SECRET:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="OAuth is not configured")

    provider = settings.OAUTH_PROVIDER.lower()
    discovery_url = OAUTH_DISCOVERY_URLS.get(provider)
    if discovery_url is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unsupported OAuth provider: {provider}",
        )

    oauth.register(
        name=provider,
        client_id=settings.OAUTH_CLIENT_ID,
        client_secret=settings.OAUTH_CLIENT_SECRET,
        server_metadata_url=discovery_url,
        client_kwargs={"scope": "openid email profile"},
    )
    return oauth.create_client(provider)


@router.get("/oauth/login")
async def oauth_login(request: Request):
    client = get_oauth_client()
    return await client.authorize_redirect(request, settings.OAUTH_REDIRECT_URI)


@router.get("/oauth/callback")
async def oauth_callback(
    request: Request,
    db: Session = Depends(get_db),
) -> Any:
    client = get_oauth_client()
    try:
        token = await client.authorize_access_token(request)
        profile = token.get("userinfo") or await client.userinfo(token=token)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth authentication failed",
        ) from exc

    email = profile.get("email") if profile else None
    if not email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="OAuth profile did not provide an email")

    user = db.query(User).filter(User.email == email).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User is not authorized to sign in")

    return {
        "access_token": create_access_token(user.id),
        "token_type": "bearer",
    }


@router.post("/password-reset/request")
def request_password_reset(
    reset_request: schemas.PasswordResetRequest,
    db: Session = Depends(get_db)
) -> Any:
    """
    Initiate a password reset flow (sends mock reset link).
    """
    user = db.query(User).filter(User.email == reset_request.email).first()
    if not user:
        # Avoid user enumeration by returning a generic success message
        return {"message": "If this email exists in our system, a password reset link has been sent."}
    
    # In a real environment, generate token, save it, and send email.
    return {"message": "Password reset email sent (Mock). Use token 'mock-token' to verify."}


@router.post("/password-reset/confirm")
def confirm_password_reset(
    reset_confirm: schemas.PasswordResetConfirm,
    db: Session = Depends(get_db)
) -> Any:
    """
    Confirm password reset using the token sent via email.
    """
    if reset_confirm.token != "mock-token":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token"
        )
    # In a real environment, look up token, find user, update password.
    return {"message": "Password has been reset successfully."}
