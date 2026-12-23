"""车辆拍卖领域数据集的独立配置入口。"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DatasetProfile:
    name: str
    db_path: Path
    semantic_path: Path


def resolve_profile(profile: DatasetProfile | str | None = None) -> DatasetProfile:
    from dataset.v1 import PROFILE

    if profile is None or profile == "v1":
        return PROFILE
    name = profile.name if isinstance(profile, DatasetProfile) else profile
    if name == "v2":
        raise ValueError("v2 尚未接入")
    if name != "v1":
        raise ValueError(f"不支持的数据集：{name}；当前只支持 v1")
    return profile


def resolve_tool_profile(profile: DatasetProfile | str | None = None) -> DatasetProfile:
    name = profile.name if isinstance(profile, DatasetProfile) else profile
    if name == 'v2':
        from dataset.v2 import PROFILE
        return profile if isinstance(profile, DatasetProfile) else PROFILE
    return resolve_profile(profile)


def resolve_agent_profile(profile: DatasetProfile | str | None = None) -> DatasetProfile:
    return resolve_tool_profile(profile)
