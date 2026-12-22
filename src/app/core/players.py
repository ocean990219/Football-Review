"""球员属于事件。联想和冲突检查只查看调用方传入的项目快照。"""

from dataclasses import dataclass, replace

from .models import EventPlayer, Project

_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


class PlayerConflict(ValueError):
    """球员资料或归属有歧义，须确认后再应用。"""


@dataclass(frozen=True, slots=True)
class PlayerSuggestion:
    team: str
    shirt_no: int | None
    name: str


def normalize_number(value: str | int | None) -> int | None:
    """将全角和零填充号码转成整数。空串视为未填，非法格式抛 ValueError。"""
    if value is None:
        return None
    if isinstance(value, str):
        text, numeric = player_query(value)
        if not text:
            return None
        if numeric and len(text) <= 3:
            value = int(text)
    if type(value) is not int or not 0 <= value <= 999:
        raise ValueError("球衣号码须为 0 至 999 的整数")
    return value


def player_query(value: str | int) -> tuple[str, bool]:
    """返回查询文本与是否按号码查找。超出号码范围的纯数字查询不会误匹配姓名。"""
    text = str(value).strip().translate(_DIGITS)
    if text.isascii() and text.isdigit():
        return text.lstrip("0") or "0", True
    return text.casefold(), False


def suggest_players(
    project: Project, prefix: str, team: str = "",
) -> tuple[PlayerSuggestion, ...]:
    """按号码或姓名前缀返回本场候选，保留不同球队和同号异名选项。"""
    query, numeric = player_query(prefix)
    team = team.strip()
    teams = {e.event_id: e.team for e in project.events}
    suggestions = {}
    for player in project.event_players:
        owner = teams[player.event_id]
        if team and team != owner:
            continue
        number = player.shirt_no
        name = player.name.casefold()
        if numeric:
            if number is None or not str(number).startswith(query):
                continue
        elif not name.startswith(query):
            continue
        suggestions.setdefault(
            (owner, number, name), PlayerSuggestion(owner, number, player.name),
        )
    return tuple(suggestions.values())


def _check_conflicts(
    project: Project, team: str, number: int | None, name: str,
    *, combine: bool,
) -> None:
    same_team = {e.event_id for e in project.events if e.team == team}
    warnings = []
    for player in project.event_players:
        if player.event_id not in same_team:
            continue
        other = player.shirt_no
        if player.name.casefold() == name.casefold():
            if other is None or number is None:
                warnings.append(f"“{name}”有同名记录缺少号码。")
        elif number is not None and number == other and player.name:
            warnings.append(f"{number} 号已有姓名“{player.name}”。")
    if warnings:
        if combine:
            question = f"确认将本事件的 {number} 号和“{name}”合为一条球员关联吗？"
        else:
            question = f"请核对，确认在本事件关联“{name}”吗？"
        raise PlayerConflict("".join(dict.fromkeys(warnings)) + question)


def add_player(
    project: Project, event_id: int, shirt_no: str | int | None = None, name: str = "",
    *, confirmed: bool = False,
) -> Project:
    """加入或补全当前事件球员。无效资料抛 ValueError，需核对时抛 PlayerConflict。"""
    team = project.event(event_id).team
    number = normalize_number(shirt_no)
    if not isinstance(name, str):
        raise ValueError("球员姓名须为文本")
    name = name.strip()
    if number is None and not name:
        raise ValueError("请至少填写球衣号码或姓名")

    # 同一事件内已有的号码或纯姓名先去重，避免其它回合的歧义引发重复确认。
    local = [p for p in project.event_players if p.event_id == event_id]
    key = name.casefold()
    numbered = {p.shirt_no: p for p in local if p.shirt_no is not None}
    names = {p.name.casefold(): p for p in local if p.shirt_no is None}
    existing = numbered.get(number)
    partial = names.get(key)
    if existing and (not name or existing.name.casefold() == key):
        return project
    if number is None and partial:
        return project
    if name and not confirmed:
        _check_conflicts(
            project, team, number, name, combine=bool(existing and partial),
        )
    if number is None and any(p.name.casefold() == key for p in local):
        return project  # 补录时不清空同一事件已有号码。
    if existing and partial:
        project = remove_player(project, partial.player_id)
    existing = existing or partial
    if existing:
        edited = replace(existing, shirt_no=number, name=name)
        return replace(project, event_players=tuple(
            edited if p is existing else p for p in project.event_players
        ))
    player_id = max((p.player_id for p in project.event_players), default=0) + 1
    entry = EventPlayer(player_id, event_id, number, name)
    return replace(project, event_players=(*project.event_players, entry))


def remove_player(project: Project, player_id: int) -> Project:
    """仅移除指定关联。编号无效或不存在时抛 ValueError。"""
    kept = tuple(p for p in project.event_players if p.player_id != player_id)
    if type(player_id) is not int or len(kept) == len(project.event_players):
        raise ValueError("请选择已有球员条目")
    return replace(project, event_players=kept)
