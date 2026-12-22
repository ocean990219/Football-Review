"""片段库只读视图，保留原库顺序。"""

from .models import Clip, Project
from .players import player_query


def filter_clips(
    project: Project, team: str = "", player: str | int = "",
    event_type: int | None = None,
) -> tuple[Clip, ...]:
    """球队和号码精确匹配，姓名忽略大小写包含匹配。无条件时含手选片段。"""
    team = team.strip()
    query, numeric = player_query(player)
    if not team and not query and event_type is None:
        return project.clips
    matched = {
        event.event_id for event in project.events
        if (not team or event.team == team)
        and (event_type is None or event.event_type == event_type)
    }
    if query:
        matched.intersection_update(
            p.event_id for p in project.event_players
            if (str(p.shirt_no) == query if numeric else query in p.name.casefold())
        )
    return tuple(clip for clip in project.clips if clip.event_id in matched)
