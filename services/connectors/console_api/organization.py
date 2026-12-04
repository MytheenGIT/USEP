"""The organization this server runs for: the one tenant row, edited by the administrator in Settings."""

from __future__ import annotations

from uuid import UUID

from console_api.models import Organization, OrganizationUpdate
from sqlalchemy import text


async def get_organization(session_factory, tenant_id: UUID) -> Organization | None:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT t_name, t_address, t_website FROM tenant WHERE id = :tenant"), {"tenant": tenant_id}
            )
        ).first()
    if row is None:
        return None
    return Organization(name=row.t_name or "", address=row.t_address, website=row.t_website)


async def update_organization(session_factory, tenant_id: UUID, body: OrganizationUpdate) -> bool:
    """Returns False when the tenant row is missing (the seed did not run)."""
    async with session_factory() as session, session.begin():
        result = await session.execute(
            text("UPDATE tenant SET t_name = :name, t_address = :address, t_website = :website WHERE id = :tenant"),
            {"name": body.name.strip(), "address": body.address or None, "website": body.website or None, "tenant": tenant_id},
        )
    return result.rowcount == 1
