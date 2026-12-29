"""Deployment identity boundary shared by the workbench and Knowledge Studio."""
import os
from secrets import compare_digest

from fastapi import Depends, Header, Request

from ihub_semantic import store


def gateway_identity(request: Request):
    """A trusted gateway strips client identity headers and supplies all three values."""
    if os.environ.get("CATALOG_IDENTITY_MODE", "demo") == "demo":
        return None
    secret = os.environ.get("CATALOG_GATEWAY_KEY", "")
    key = request.headers.get("X-Catalog-Gateway-Key", "")
    user, role = request.headers.get("X-User", ""), request.headers.get("X-Role", "")
    if (os.environ.get("CATALOG_IDENTITY_MODE") != "trusted_proxy" or not secret or
            not compare_digest(secret.encode(), key.encode()) or not 0 < len(user.strip()) <= 180 or
            role not in (*store.ROLES, "viewer")):
        raise store.PermissionDenied("A trusted workspace identity is required")
    return {"name": user, "role": role}


def current_user(request: Request, x_user: str | None = Header(default=None), x_role: str | None = Header(default=None)) -> dict:
    return getattr(request.state, "identity", None) or {"name": x_user or "j.doe", "role": x_role or "developer"}


def editor(user: dict = Depends(current_user)) -> dict:
    if user["role"] not in store.ROLES:
        raise store.PermissionDenied("Viewers can ask questions and report issues, but cannot change the model. "
                                     "Switch to a business owner, developer or reviewer.")
    return user


def observer(user: dict = Depends(current_user)) -> dict:
    """Who may read recorded agent runs, which hold what other people asked and what the model was shown."""
    if user["role"] not in ("developer", "reviewer"):
        raise store.PermissionDenied("Agent runs are open to developers and reviewers.")
    return user


def remover(user: dict = Depends(editor)) -> dict:
    """Who may propose deleting objects and domains, restore them, and abandon or reopen change sets. Every editor
    today; a deletion still takes effect only when a reviewer publishes it. Narrow the roles here for production."""
    return user
