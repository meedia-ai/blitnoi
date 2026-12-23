# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`_blitnoi.pyi` describes the native module as it is: every function and
class it has, with the parameters it takes, so that type checkers and
editors see what the Python layer calls."""

import ast
import inspect
from pathlib import Path

from blitnoi import _blitnoi

STUB = Path(_blitnoi.__file__).with_name("_blitnoi.pyi")


def _stubbed() -> dict[str, ast.stmt]:
    names: dict[str, ast.stmt] = {}
    for node in ast.parse(STUB.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef | ast.ClassDef):
            names[node.name] = node
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names[node.target.id] = node
    return names


def _parameters(function: ast.FunctionDef) -> list[str]:
    arguments = function.args
    variadic = [arguments.vararg] if arguments.vararg else []
    keywords = [arguments.kwarg] if arguments.kwarg else []
    return [
        argument.arg
        for argument in (
            arguments.posonlyargs
            + arguments.args
            + variadic
            + arguments.kwonlyargs
            + keywords
        )
    ]


def test_the_stub_names_everything_the_module_has():
    native = {name for name in dir(_blitnoi) if not name.startswith("__")}

    assert sorted(native - set(_stubbed())) == []


def test_the_stub_gives_each_function_its_parameters():
    differ = []
    for name, node in _stubbed().items():
        native = getattr(_blitnoi, name, None)
        if not isinstance(node, ast.FunctionDef) or native is None:
            continue
        stubbed = _parameters(node)
        # The widgets take their protobuf's fields as keyword arguments.
        if stubbed[-1:] == ["fields"]:
            continue
        if list(inspect.signature(native).parameters) != stubbed:
            differ.append(name)

    assert differ == []


def test_the_stub_gives_each_method_its_parameters():
    differ = []
    for name, node in _stubbed().items():
        native = getattr(_blitnoi, name, None)
        if not isinstance(node, ast.ClassDef) or native is None:
            continue
        for method in node.body:
            if not isinstance(method, ast.FunctionDef) or method.name.startswith("__"):
                continue
            try:
                signature = inspect.signature(getattr(native, method.name))
            except (TypeError, ValueError):  # A property.
                continue
            if list(signature.parameters) != _parameters(method):
                differ.append(f"{name}.{method.name}")

    assert differ == []
