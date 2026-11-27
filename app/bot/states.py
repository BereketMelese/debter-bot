from aiogram.fsm.state import State, StatesGroup


class OnboardingStates(StatesGroup):
    waiting_language = State()
    waiting_privacy_consent = State()
    waiting_shop_name = State()


class SettingsStates(StatesGroup):
    waiting_new_shop_name = State()


class CustomerStates(StatesGroup):
    browsing_customers = State()
    waiting_name = State()
    confirm_duplicate_name = State()
    waiting_phone = State()
    editing_name = State()
    editing_phone = State()


class LedgerStates(StatesGroup):
    picking_customer_credit = State()
    picking_customer_payment = State()
    waiting_credit_amount = State()
    waiting_credit_note = State()
    waiting_payment_amount = State()
    confirm_overpayment = State()
