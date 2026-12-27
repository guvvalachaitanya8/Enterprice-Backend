"""Pydantic response schemas for user profiles and RBAC-protected dashboards."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.user import UserRole


class UserResponse(BaseModel):
    """Publicly safe representation of a user account (never exposes secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str
    email: str
    role: UserRole
    is_active: bool
    is_verified: bool
    created_at: datetime
    updated_at: datetime


class DashboardResponse(BaseModel):
    """Example protected dashboard payload demonstrating RBAC authorization."""

    message: str
    area: str
    user_id: uuid.UUID
    role: UserRole
