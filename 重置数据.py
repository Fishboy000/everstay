# -*- coding: utf-8 -*-
"""中文名入口：实际逻辑在 reset_data.py"""
import pathlib, runpy
runpy.run_path(str(pathlib.Path(__file__).with_name('reset_data.py')), run_name='__main__')
