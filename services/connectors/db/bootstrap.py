"""Ensures the single tenant and the single admin account exist, from settings. Idempotent, on every database."""

from __future__ import annotations

from uuid import UUID

from db.models import GroupRow, TenantRow, UserRow
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from usep.core.ids import new_id

TENANT_NAME = "USEP"


async def ensure_tenant_and_admin(engine: AsyncEngine, tenant_id: UUID, admin_email: str, password_hash: str) -> None:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        tenant = await session.get(TenantRow, tenant_id)
        if tenant is None:
            session.add(TenantRow(id=tenant_id, t_name=TENANT_NAME))
        else:
            tenant.t_name = TENANT_NAME
        if admin_email:
            role = await session.scalar(select(GroupRow.id).where(GroupRow.role_type == "ADMIN"))
            user = await session.scalar(select(UserRow).where(UserRow.user_email == admin_email))
            if user is None:
                session.add(UserRow(
                    id=new_id(), user_firstname="Admin", user_lastname="", user_tenant_id=tenant_id, user_email=admin_email,
                    user_theme="system", user_role=role, user_password=password_hash,
                ))
            else:
                user.user_password = password_hash
                user.user_tenant_id = tenant_id
        await session.commit()
