from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

EAT_TZ = ZoneInfo("Africa/Addis_Ababa")
_ETH_EPOCH_OFFSET = 1723856

AMHARIC_MONTHS: tuple[str, ...] = (
    "መስከረም",
    "ጥቅምት",
    "ኅዳር",
    "ታኅሣሥ",
    "ጥር",
    "የካቲት",
    "መጋቢት",
    "ሚያዝያ",
    "ግንቦት",
    "ሰኔ",
    "ሐምሌ",
    "ነሐሴ",
    "ጳጉሜን",
)

ENGLISH_MONTHS_SHORT: tuple[str, ...] = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def to_eat(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(EAT_TZ)


def gregorian_to_ethiopian(g_date: date) -> tuple[int, int, int]:
    """Convert Gregorian date to Ethiopian (year, month 1..13, day 1..30/6)."""
    jdn = g_date.toordinal() + 1721425
    r = (jdn - _ETH_EPOCH_OFFSET) % 1461
    n = (r % 365) + 365 * (r // 1460)
    year = 4 * ((jdn - _ETH_EPOCH_OFFSET) // 1461) + (r // 365) - (r // 1460)
    month = (n // 30) + 1
    day = (n % 30) + 1
    return year, month, day


def format_date_for_lang(dt: datetime, lang: str) -> str:
    """Render EAT date in Ethiopian calendar for Amharic, or Gregorian for English."""
    eat_dt = to_eat(dt)
    if lang == "am":
        ey, em, ed = gregorian_to_ethiopian(eat_dt.date())
        month_name = AMHARIC_MONTHS[em - 1]
        return f"{month_name} {ed}፣ {ey}"
    g = eat_dt.date()
    return f"{g.day:02d} {ENGLISH_MONTHS_SHORT[g.month - 1]} {g.year}"


def format_time_eat(dt: datetime) -> str:
    """Render 12-hour EAT timestamp (e.g. '02:35 PM')."""
    eat_dt = to_eat(dt)
    return eat_dt.strftime("%I:%M %p")
