"""The plain texts of a window, which the tree lists on a hidden desktop only.

The windows are mocks as in test_tree_page_text.py, and go through the real Tree.get_state().
"""

from unittest.mock import MagicMock

import pytest

from tests import test_tree_page_text as pages
from windows_mcp.tree.service import Tree
from windows_mcp.tree.views import TreeState
from windows_mcp.uia import (
    ButtonControl,
    CustomControl,
    PaneControl,
    PropertyId,
    Rect,
    TextControl,
)


def _capture(monkeypatch: pytest.MonkeyPatch, *elements: MagicMock, limit: int = 500) -> TreeState:
    window = pages._electron_window()
    window.root.ClassName = "Avalonia-1"
    window.root.children = list(elements)
    return pages._capture(monkeypatch, window, limit=limit)


def _text(text: str, top: int) -> MagicMock:
    return pages._element(TextControl, text, 0, top)


@pytest.fixture
def lists_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Tree, "lists_texts", True)
    monkeypatch.setattr(Tree, "_is_covered", lambda self, center: False)


def test_texts_are_listed_where_they_are(
    monkeypatch: pytest.MonkeyPatch, lists_texts: None
) -> None:
    tree_state = _capture(
        monkeypatch,
        _text("88 notes found", 0),
        pages._button("Search", 0, 40),
        _text("Done", 80),
    )

    assert pages._listed(tree_state) == [
        ("Text", "88 notes found"),
        ("Button", "Search"),
        ("Text", "Done"),
    ]
    text = tree_state.semantic_tree_to_string()
    assert '[#1] (70,10) text "88 notes found"\n' in text
    assert [node.name for node in tree_state.interactive_nodes][1] == "88 notes found"


def test_no_text_is_listed_without_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    tree_state = _capture(monkeypatch, _text("88 notes found", 0), pages._button("Search", 0, 40))

    assert pages._listed(tree_state) == [("Button", "Search")]


def test_a_name_is_not_repeated(monkeypatch: pytest.MonkeyPatch, lists_texts: None) -> None:
    button = pages._element(ButtonControl, "Save", 0, 0, [_text("Save", 0), _text("Ctrl+S", 0)])
    cell = pages._element(CustomControl, "to return", 0, 40, [_text("to return", 40)])

    tree_state = _capture(monkeypatch, button, cell)

    assert pages._listed(tree_state) == [
        ("Text", "Ctrl+S"),  # What is in a control comes before it in the tree.
        ("Button", "Save"),
        ("Text", "to return"),
    ]


def test_what_is_scrolled_out_of_sight_is_left_out(
    monkeypatch: pytest.MonkeyPatch, lists_texts: None
) -> None:
    scrolled = [_text("above", -40), _text("in sight", 20), pages._button("below", 0, 400)]
    viewer = pages._element(PaneControl, children=scrolled)
    viewer.CachedBoundingRectangle = Rect(0, 0, 300, 100)
    viewer.GetCachedPattern.return_value = MagicMock(VerticallyScrollable=False)

    tree_state = _capture(monkeypatch, viewer, _text("beside it", 400))

    assert pages._listed(tree_state) == [("Text", "in sight"), ("Text", "beside it")]
    assert tree_state.out_of_sight == ["above"]


def test_controls_and_the_first_texts_count_more_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, lists_texts: None
) -> None:
    texts = [_text(f"text {number}", 40 * number) for number in range(4)]

    tree_state = _capture(monkeypatch, *texts, pages._button("Search", 0, 400), limit=3)

    assert pages._listed(tree_state) == [
        ("Text", "text 0"),
        ("Text", "text 1"),
        ("Button", "Search"),
    ]
    assert tree_state.truncated


def test_a_menu_that_is_also_in_the_tree_of_its_owner_is_listed_once(
    monkeypatch: pytest.MonkeyPatch, lists_texts: None
) -> None:
    window = pages._electron_window()
    item = pages._button("Copy", 0, 40)
    item.GetCachedPropertyValue.side_effect = {
        PropertyId.LegacyIAccessibleRoleProperty: pages.ROLES[ButtonControl],
        PropertyId.RuntimeIdProperty: (42, 7),
    }.get
    window.root.ClassName = "Avalonia-1"
    window.root.children = [item]
    other_windows = Tree.get_state
    monkeypatch.setattr(
        Tree,
        "get_state",
        lambda self, handle, others, **options: other_windows(self, 1, [2], **options),
    )

    tree_state = pages._capture(monkeypatch, window)

    assert [node.name for node in tree_state.interactive_nodes] == ["Copy"]
