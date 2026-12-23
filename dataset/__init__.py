"""车辆拍卖领域数据集配置。"""

from dataset.profile import DatasetProfile, resolve_profile, resolve_tool_profile, resolve_agent_profile
from dataset.v1 import PROFILE as V1_PROFILE

__all__ = ["DatasetProfile", "resolve_profile", "resolve_tool_profile", "resolve_agent_profile", "V1_PROFILE"]
