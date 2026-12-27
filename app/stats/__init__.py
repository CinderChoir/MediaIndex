"""Stats blueprint: the Stats page, its JSON, and the traffic counter."""
from flask import Blueprint

stats_bp = Blueprint('stats', __name__)

from . import routes  # noqa: E402,F401
