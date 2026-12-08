"""Read the live service catalogue. All queries respect visibility flags."""
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.database.models import Service, ServiceCategory

PAGE_SIZE = 6


async def list_categories(session: AsyncSession) -> list[ServiceCategory]:
    result = await session.scalars(
        select(ServiceCategory)
        .where(ServiceCategory.is_active.is_(True))
        .order_by(ServiceCategory.sort_order, ServiceCategory.name, ServiceCategory.id)
    )
    return list(result.all())


async def get_category(session: AsyncSession, category_id: int) -> ServiceCategory | None:
    return await session.scalar(select(ServiceCategory).where(
        ServiceCategory.id == category_id, ServiceCategory.is_active.is_(True)
    ))


async def list_services(session: AsyncSession, category_id: int) -> list[Service]:
    result = await session.scalars(
        select(Service).options(defer(Service.image_url)).join(ServiceCategory, ServiceCategory.id == Service.category_id)
        .where(Service.category_id == category_id, Service.is_active.is_(True),
               ServiceCategory.is_active.is_(True))
        .order_by(Service.sort_order, Service.name, Service.id)
    )
    return list(result.all())


async def get_service(session: AsyncSession, service_id: int) -> Service | None:
    return await session.scalar(
        select(Service).join(ServiceCategory, ServiceCategory.id == Service.category_id)
        .where(Service.id == service_id, Service.is_active.is_(True),
               ServiceCategory.is_active.is_(True))
    )


def paginate(items: list, page: int) -> tuple[list, int, int]:
    """Return page contents, clamped zero-based page, and page count."""
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    return items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], page, pages


def format_price(price: Decimal | None, unit: str | None = None) -> str:
    if price is None:
        return 'По согласованию'
    amount = f'{price:,.2f}'.replace(',', ' ').replace('.', ',')
    if amount.endswith(',00'):
        amount = amount[:-3]
    return f'{amount} ₽' + (f' / {unit.strip()[:100]}' if unit and unit.strip() else '')


def service_text(service: Service) -> str:
    description = service.description.strip()[:3000] or 'Подробности уточнит диспетчер.'
    return (f'{service.name}\n\n{description}\n\n'
            f'Стоимость по каталогу: {format_price(service.price, service.price_unit)}\n\n'
            'Итоговую стоимость и время выполнения работ согласует диспетчер.')
