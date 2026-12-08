from aiogram.fsm.state import State, StatesGroup


class Registration(StatesGroup):
    full_name = State()
    phone = State()
    confirm = State()


class RequestDraft(StatesGroup):
    priority = State()
    comment = State()
    materials = State()
    confirm = State()
