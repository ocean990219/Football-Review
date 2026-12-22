"""同一项目内的球员关联、冲突确认和跨素材联想。"""

from dataclasses import replace

import pytest

from app.core.events import mark, update_event
from app.core.models import AssetRecord, EventPlayer, Project
from app.core.players import (
    PlayerConflict, PlayerSuggestion, add_player, remove_player, suggest_players,
)


@pytest.fixture
def match():
    first = AssetRecord(1, "A", 100, "a" * 64, 60000, 320, 180, True, 1)
    second = replace(first, asset_id=2, path="B", sha256="b" * 64)
    project = Project(assets=(first, second))
    for i, (source, team) in enumerate(((1, " 蓝队 "), (2, "蓝队"), (2, "红队")), 1):
        project = mark(project, source, 5000, 1, i)
        project = update_event(project, i, team=team)
    return project


@pytest.mark.parametrize("number, expected", [
    (" ０１１ ", 11), ("0", 0), (999, 999), ("００", 0), ("９9９", 999),
])
def test_number_and_same_event_duplicates(match, number, expected):
    project = add_player(match, 1, number, " Lee  ")
    assert project.event(1).team == "蓝队"
    assert project.event_players == (EventPlayer(1, 1, expected, "Lee"),)
    for duplicate in (expected, f"{expected:03d}"):
        assert add_player(project, 1, duplicate, "lee") == project
        assert add_player(project, 1, duplicate, "") == project
    project.validate()


@pytest.mark.parametrize("number", [
    "", None, "  ", -1, 1000, "１０００", "1.0", "A1", "+11", False, 11.0,
])
def test_invalid_number_or_missing_player(match, number):
    with pytest.raises(ValueError):
        add_player(match, 1, number, "  ")
    assert not match.event_players


def test_name_only_and_removal_are_event_scoped(match):
    project = add_player(match, 1, None, "  Groß ")
    assert add_player(project, 1, "", "GROSS") == project
    project = add_player(project, 3, "", "Groß")
    assert remove_player(project, 1).event_players == (EventPlayer(2, 3, None, "Groß"),)
    assert len(project.event_players) == 2
    with pytest.raises(ValueError):
        remove_player(project, 99)


def test_project_local_suggestions_and_teams(match):
    project = add_player(match, 1, 11, "Alex")
    project = add_player(project, 2, 11, "Alex")
    project = add_player(project, 2, 9, "ALEXander")
    project = add_player(project, 3, 11, "小林")
    blue = PlayerSuggestion("蓝队", 11, "Alex")
    red = PlayerSuggestion("红队", 11, "小林")
    assert suggest_players(project, "０１") == (blue, red)
    assert suggest_players(project, "11", " 蓝队 ") == (blue,)
    assert suggest_players(project, "小") == (red,)
    assert suggest_players(project, "alEX") == (
        blue, PlayerSuggestion("蓝队", 9, "ALEXander"),
    )
    assert not suggest_players(project, "lex")
    assert not suggest_players(match, "11")


def test_conflict_requires_confirmation_before_replacing_name_or_team(match):
    project = add_player(match, 1, "011", "小王")
    with pytest.raises(PlayerConflict, match="小王"):
        add_player(project, 1, 11, "小李")
    changed = add_player(project, 1, 11, "小李", confirmed=True)
    assert project.event_players[0].name == "小王"
    assert changed.event_players == (EventPlayer(1, 1, 11, "小李"),)
    with pytest.raises(PlayerConflict, match="小李"):
        add_player(changed, 2, 11, "小王")
    with pytest.raises(PlayerConflict, match="球队"):
        update_event(changed, 1, team="红队")
    moved = update_event(changed, 1, team=" 红队 ", confirmed=True)
    assert moved.event(1).team == "红队" and changed.event(1).team == "蓝队"
    assert moved.event_players == changed.event_players
    assert add_player(moved, 2, 11, "小王").event_players[-1].name == "小王"


def test_missing_number_prompts_then_enriches_same_event(match):
    project = add_player(match, 1, "", "小王")
    with pytest.raises(PlayerConflict, match="小王"):
        add_player(project, 2, "", "小王")
    with pytest.raises(PlayerConflict, match="小王"):
        add_player(project, 1, 9, "小王")
    changed = add_player(project, 1, 9, "小王", confirmed=True)
    assert changed.event_players == (EventPlayer(1, 1, 9, "小王"),)
    with pytest.raises(PlayerConflict):
        add_player(changed, 2, "", "小王")
    assert project.event_players[0].shirt_no is None


def test_confirm_only_changes_current_event_and_preserves_known_number(match):
    first = add_player(match, 1, 0, "Alex")
    with pytest.raises(PlayerConflict):
        add_player(first, 1, name="alex")
    assert add_player(first, 1, name="alex", confirmed=True) == first
    second = add_player(first, 2, 0, "LEE", confirmed=True)
    assert second.event_players == (
        EventPlayer(1, 1, 0, "Alex"), EventPlayer(2, 2, 0, "LEE"),
    )
    assert len(suggest_players(second, "０", "蓝队")) == 2


def test_confirm_link_of_two_partial_entries(match):
    project = add_player(match, 1, 9)
    project = add_player(project, 1, name="Rio")
    with pytest.raises(PlayerConflict, match="Rio"):
        add_player(project, 1, 9, "Rio")
    assert len(project.event_players) == 2
    edited = add_player(project, 1, 9, "Rio", confirmed=True)
    assert edited.event_players == (EventPlayer(1, 1, 9, "Rio"),)
