"""Starting another engine from the measuring tools."""
import sys
from pathlib import Path

from engine.tools.sprt import engine_args
from engine.uci_client import engine_command


def test_relative_program_belongs_to_its_checkout(tmp_path):
    assert engine_command('.venv/bin/python -m core.uci', tmp_path) == [
        str(tmp_path.resolve() / '.venv/bin/python'), '-m', 'core.uci']


def test_program_on_the_path_is_left_alone():
    assert engine_command('stockfish') == ['stockfish']


def test_default_is_v1():
    command = engine_command(None)
    assert command[1:] == ['-m', 'engine.uci']
    assert Path(command[0]).exists() or command[0] == sys.executable


def test_sprt_side_can_be_any_engine(tmp_path):
    assert engine_args('v2', str(tmp_path), 'python3 -m core.uci') == [
        '-engine', 'cmd=python3', 'name=v2', f'dir={tmp_path}', 'args=-m core.uci']
