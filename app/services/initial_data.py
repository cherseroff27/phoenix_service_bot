"""Initial catalogue only; runtime reads the database, not this module."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import RequestStatus, Service, ServiceCategory

# code, display name, price in RUB, provisional short description
CATALOG = (
    ("cleaning", "Феникс Клининг", (
        ("solar_panels", "Мойка солнечных батарей", 10000, "Очистка поверхности солнечных панелей от загрязнений."),
        ("industrial_equipment", "Мойка производственного оборудования", 20000, "Очистка производственного оборудования."),
        ("dishes", "Чистая посуда", 5000, "Мойка посуды и кухонных принадлежностей."),
        ("upholstery", "Чистка мягкой мебели и текстиля", 5000, "Очистка мягкой мебели и текстильных поверхностей."),
        ("bathroom", "Сияющий санузел", 5000, "Уборка санузла и очистка сантехники."),
        ("ideal_kitchen", "Идеальная кухня", 5000, "Уборка кухни и очистка кухонных поверхностей."),
        ("windows", "Чистые окна", 5000, "Мойка окон."),
        ("deep_clean", "Генеральная уборка", 18000, "Комплексная уборка помещений."),
        ("clean_home", "Чистый дом", 5000, "Уборка жилых помещений."),
        ("subscription", "Абонемент на чистоту", 20000, "Регулярная уборка по согласованному графику."),
        ("degrease_kitchen", "Кухня без жира", 5000, "Очистка кухонных поверхностей от жировых загрязнений."),
        ("store", "Чистый магазин", 5000, "Уборка торговых помещений."),
        ("wardrobe", "Порядок в шкафах", 5000, "Наведение порядка в шкафах."),
        ("office", "Чистый офис", 5000, "Уборка офисных помещений."),
        ("bedroom", "Свежая спальня", 5000, "Уборка спальни."),
    )),
    ("territory", "Феникс Территория", (
        ("sale_preparation", "Подготовка к продаже", 5000, "Приведение двора в порядок перед продажей дома."),
        ("seasonal_clean", "Сезонная уборка", 5000, "Сезонная уборка территории."),
        ("landscape", "Ландшафтный дизайн", 10000, "Работы по оформлению и благоустройству участка."),
        ("trees", "Спил и обрезка деревьев", 5000, "Спил и обрезка деревьев по согласованию."),
        ("waste", "Погрузка и вывоз мусора", 5000, "Погрузка и вывоз мусора."),
        ("garden", "Уход за палисадником", 5000, "Уход за палисадником и прилегающими насаждениями."),
        ("weekly", "Регулярная еженедельная уборка территории", 5000, "Еженедельная уборка территории по согласованному графику."),
        ("weeds", "Уборка бурьяна", 5000, "Очистка участка от зарослей и бурьяна."),
        ("deep_yard", "Генеральная уборка территории", 10000, "Комплексная уборка территории."),
        ("furniture_removal", "Вывоз старой мебели и хлама", 5000, "Вывоз ненужной мебели и вещей."),
        ("garages", "Расчистка гаражей и сараев", 5000, "Расчистка гаражей и хозяйственных построек."),
        ("clean_yard", "Чистый двор", 5000, "Уборка двора и придомовой территории."),
    )),
    ("service", "Феникс Сервис", (
        ("handyman", "Мастер на все руки", 1250, "Мелкие бытовые работы и ремонт."),
        ("equipment_repair", "Ремонт генераторов и техники", 1250, "Диагностика и ремонт генераторов и бытовой техники."),
        ("electrician", "Услуги электрика", 1250, "Диагностика и выполнение электротехнических работ."),
        ("heating", "Мастер по отоплению квартир", 1250, "Обслуживание и диагностика отопления квартир."),
        ("plumbing", "Услуги сантехника", 1250, "Диагностика и выполнение сантехнических работ."),
    )),
)

STATUS_ROWS = (
    ("new", "Новая", ["in_progress"], True, False, False),
    ("in_progress", "В работе", ["agreed", "rejected"], False, False, False),
    ("agreed", "Согласована", ["performing", "rejected"], False, False, False),
    ("performing", "Выполняется", ["completed", "rejected"], False, False, False),
    ("completed", "Выполнена", [], False, True, False),
    ("rejected", "Отказ", [], False, True, True),
)


async def seed_initial_data(session: AsyncSession) -> dict[str, int]:
    """Insert missing records; caller owns transaction. Never update existing records."""
    counts = {"categories": 0, "services": 0, "statuses": 0}
    for order, (code, name, transitions, initial, terminal, reason) in enumerate(STATUS_ROWS, 1):
        stmt = insert(RequestStatus).values(
            code=code, name=name, allowed_transitions=transitions,
            is_initial=initial, is_terminal=terminal, requires_reason=reason,
            sort_order=order,
        ).on_conflict_do_nothing(index_elements=[RequestStatus.code]).returning(RequestStatus.code)
        counts["statuses"] += (await session.scalar(stmt)) is not None
    for order, (code, name, services) in enumerate(CATALOG, 1):
        stmt = insert(ServiceCategory).values(code=code, name=name, sort_order=order).on_conflict_do_nothing(
            index_elements=[ServiceCategory.code]).returning(ServiceCategory.id)
        category_id = await session.scalar(stmt)
        if category_id is None:
            category_id = await session.scalar(select(ServiceCategory.id).where(ServiceCategory.code == code))
        else:
            counts["categories"] += 1
        if category_id is None:
            raise RuntimeError("Category missing after insert")
        for position, (service_code, title, price, description) in enumerate(services, 1):
            stmt = insert(Service).values(
                category_id=category_id, code=f"{code}.{service_code}", name=title,
                description=description, price=price,
                price_unit="час" if code == "service" else None,
                sort_order=position,
            ).on_conflict_do_nothing(index_elements=[Service.code]).returning(Service.id)
            counts["services"] += (await session.scalar(stmt)) is not None
    return counts
