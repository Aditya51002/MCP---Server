"""One line per app."""
from core import register

from . import calendar, github

register("github", github.ACTIONS, github.status, github.FIX)
register("calendar", calendar.ACTIONS, calendar.status, calendar.FIX)
