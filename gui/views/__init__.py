# -*- coding: utf-8 -*-
"""四个标签页视图。"""

from .browse import BrowseView
from .deps import DepsView
from .logs import LogsView
from .verify import VerifyView

__all__ = ["BrowseView", "DepsView", "LogsView", "VerifyView"]
