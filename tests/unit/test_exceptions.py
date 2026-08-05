"""契约单测：exceptions.py 异常层级。"""
from __future__ import annotations

import pytest

from deskpilot.exceptions import (
    DeskPilotError,
    ElementNotFound,
    LLMUnavailableError,
    ProfileNotFoundException,
    StaleElementError,
    UIAError,
    WindowNotFound,
)


def test_all_inherit_base():
    for exc_cls in (ProfileNotFoundException, UIAError, ElementNotFound,
                    StaleElementError, WindowNotFound, LLMUnavailableError):
        assert issubclass(exc_cls, DeskPilotError)


def test_uia_subclass_hierarchy():
    assert issubclass(ElementNotFound, UIAError)
    assert issubclass(StaleElementError, UIAError)


def test_context_carried():
    err = ElementNotFound("未找到", context={"automation_id": "btn1", "name": "保存"})
    assert err.context["automation_id"] == "btn1"
    assert str(err) == "未找到"


def test_default_context_is_empty_dict():
    err = DeskPilotError("x")
    assert err.context == {}


def test_raise_and_catch_base():
    with pytest.raises(DeskPilotError):
        raise ProfileNotFoundException("无 Profile", context={"app": "SAP"})
