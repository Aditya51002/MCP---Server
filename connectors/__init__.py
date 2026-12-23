"""One line per app."""
from core import register

from . import github

register("github", github.ACTIONS, github.status, github.FIX)
