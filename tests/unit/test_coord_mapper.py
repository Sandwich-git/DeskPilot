"""单测：perception/coord_mapper.py（DPI 等比换算，纯逻辑）。"""
from __future__ import annotations

from deskpilot.perception.coord_mapper import CoordMapper


def test_scale_same_size():
    m = CoordMapper(calibration_size=(1920, 1080))
    assert m.scale((1920, 1080)) == (1.0, 1.0)


def test_ax_proportional():
    m = CoordMapper(calibration_size=(1920, 1080))
    assert m.ax(960, 3840) == 1920  # 2 倍宽


def test_ay_proportional():
    m = CoordMapper(calibration_size=(1920, 1080))
    assert m.ay(540, 2160) == 1080  # 2 倍高


def test_apt_point():
    m = CoordMapper(calibration_size=(1000, 1000))
    assert m.apt((100, 200), (2000, 3000)) == (200, 600)


def test_rect_scaling():
    m = CoordMapper(calibration_size=(1000, 1000))
    assert m.rect((10, 20, 100, 50), (2000, 2000)) == (20, 40, 200, 100)


def test_zero_calibration_no_division_error():
    m = CoordMapper(calibration_size=(0, 0))
    assert m.scale((100, 100)) == (1.0, 1.0)
