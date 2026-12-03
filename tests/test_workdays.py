"""Workdays and the six holidays (core/workdays.py, config/holidays.yaml)."""
from datetime import date

from core import workdays

RULES = {"schedule": {"work_hours": "09:00-17:00", "workdays": ["mon", "tue", "wed", "thu", "fri"]}}


def test_the_six_holidays_and_no_others():
    names = {d: workdays.holiday(d) for d in (date(2027, 1, 1), date(2027, 5, 31), date(2027, 7, 4), date(2027, 9, 6),
                                              date(2026, 11, 26), date(2026, 12, 25))}
    assert list(names.values()) == ["New Year's Day", "Memorial Day", "Independence Day", "Labor Day",
                                    "Thanksgiving", "Christmas Day"]
    assert workdays.holiday(date(2027, 1, 18)) is None                 # MLK Day: not one of the six
    assert workdays.holiday(date(2027, 5, 24)) is None                 # a Monday in May, but not the last


def test_a_workday_a_weekend_a_holiday_and_what_they_said():
    assert workdays.today(RULES, date(2026, 12, 2)) == {"working": True, "hours": "09:00-17:00", "why": "workday"}
    assert workdays.today(RULES, date(2026, 12, 5))["working"] is False                   # Saturday
    assert workdays.today(RULES, date(2026, 12, 25)) == {"working": False, "hours": None, "why": "Christmas Day"}
    said = {**RULES, "work_days_said": {"2026-12-25": True}}
    assert workdays.today(said, date(2026, 12, 25))["working"] is True                    # "I'm working today"
    assert workdays.today({}, date(2026, 12, 2))["working"] is None                       # never told us
