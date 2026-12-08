#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 下肢功能足底压力评估协议、7 维度满分 100 分权重与普通人参考标准（单一事实来源）。

严格对应：
  - 下肢功能评估_精简动作方案V2.docx
  - 评估动作精简说明.docx
  - 确认决策：面向确诊肌少症患者，不分人群类型，统一 0+4 流程，7 维度 100 分，双标准对比。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from mat_profile import FACING_AWAY_CHAIR, FACING_WALL


PROTOCOL_VERSION = "V2.0"

# 动作代码常量
ACTION_QUIET_STAND = "QUIET_STAND"
ACTION_SIT_TO_STAND = "SIT_TO_STAND"
ACTION_HEEL_RAISE = "HEEL_RAISE"
ACTION_SINGLE_LEG = "SINGLE_LEG"
ACTION_STEPPING = "STEPPING"

ACTION_ORDER = (
    ACTION_QUIET_STAND,
    ACTION_SIT_TO_STAND,
    ACTION_HEEL_RAISE,
    ACTION_SINGLE_LEG,
    ACTION_STEPPING,
)

# 支撑方式标签（轻量记录，不对其他 6 个维度做额外手动折减）
SUPPORT_NONE = "NONE"
SUPPORT_ONE_HAND = "ONE_HAND"
SUPPORT_TWO_HANDS = "TWO_HANDS"

SUPPORT_LABELS = {
    SUPPORT_NONE: "无支撑",
    SUPPORT_ONE_HAND: "单手扶",
    SUPPORT_TWO_HANDS: "双手扶",
}

SIDE_BOTH = "BOTH"
SIDE_LEFT = "LEFT"
SIDE_RIGHT = "RIGHT"

SIDE_LABELS = {
    SIDE_BOTH: "双足",
    SIDE_LEFT: "左脚支撑",
    SIDE_RIGHT: "右脚支撑",
}


@dataclass(frozen=True)
class ActionDefinition:
    stage_order: int
    code: str
    name: str
    short_name: str
    evaluation_focus: str
    default_facing: str
    target_reps: int             # 目标次数（计时动作设为 0）
    target_duration_sec: int     # 标称/上限时长（秒）
    auto_finish_on_time: bool    # 到达 target_duration_sec 自动结束
    min_finish_sec: int          # 允许手动提前结束的最短秒数
    rest_between_trials_sec: int # 同动作遍/组间休息倒计时（秒）
    is_mandatory: bool           # 准备0静立称重为必做项
    instructions: str
    safety_tip: str
    facing_tip: str


ACTION_DEFINITIONS: Dict[str, ActionDefinition] = {
    ACTION_QUIET_STAND: ActionDefinition(
        stage_order=0,
        code=ACTION_QUIET_STAND,
        name="准备：静立称重",
        short_name="静立称重",
        evaluation_focus="建立体重基准（用于计算手扶支撑依赖比例）",
        default_facing=FACING_AWAY_CHAIR,
        target_reps=0,
        target_duration_sec=10,
        auto_finish_on_time=True,
        min_finish_sec=5,
        rest_between_trials_sec=0,
        is_mandatory=True,
        instructions=(
            "1. 受试者脱鞋（或穿薄袜），站在传感垫中央，双脚与肩同宽。\n"
            "2. 双手自然下垂，目视前方，保持安静站立 10 秒。\n"
            "3. 若不能独立站立，可在双手轻扶下完成并勾选下方“轻扶标注”。"
        ),
        safety_tip="此环节为后续支撑依赖度计算的体重基准（必做）；衰弱受试者旁须有人保护。",
        facing_tip="站立朝向：背对短边靠椅，面向传感垫另一短边（长边平行靠墙）。",
    ),
    ACTION_SIT_TO_STAND: ActionDefinition(
        stage_order=1,
        code=ACTION_SIT_TO_STAND,
        name="动作 1：坐站起立",
        short_name="坐站起立",
        evaluation_focus="下肢力量、坐-站转移能力与左右负重均衡",
        default_facing=FACING_AWAY_CHAIR,
        target_reps=5,
        target_duration_sec=180,
        auto_finish_on_time=False,
        min_finish_sec=3,
        rest_between_trials_sec=60,
        is_mandatory=False,
        instructions=(
            "1. 坐在短边外靠椅前半部，背部离椅背，双脚平放传感垫上与肩同宽。\n"
            "2. 听到“开始”后，以安全的最快速度完全站直再坐下，连续完成 5 次。\n"
            "3. 建议做 2 遍（间休 1 分钟）；完成第 1 遍即可结束，未满 5 次按实际次数折算。"
        ),
        safety_tip="安全提示：靠椅须靠墙放稳、椅脚不压垫面；衰弱受试者身旁须有人保护。",
        facing_tip="站立朝向：背靠短边椅子，起立后面向传感垫另一短边。",
    ),
    ACTION_HEEL_RAISE: ActionDefinition(
        stage_order=2,
        code=ACTION_HEEL_RAISE,
        name="动作 2：提踵",
        short_name="提踵",
        evaluation_focus="小腿力量、踝关节控制与肌肉耐力",
        default_facing=FACING_WALL,
        target_reps=10,
        target_duration_sec=180,
        auto_finish_on_time=False,
        min_finish_sec=3,
        rest_between_trials_sec=30,
        is_mandatory=False,
        instructions=(
            "1. 面对墙或桌子站在传感垫中央，双脚与肩同宽。\n"
            "2. 缓慢抬起双侧脚跟至最高处，停顿约 1 秒后缓慢放下，连续 10 次为 1 组。\n"
            "3. 建议做 2 组（间休 30 秒）；完成第 1 组即可结束，未满 10 次按实际次数折算。"
        ),
        safety_tip="安全提示：只做抬脚跟，严禁做抬脚尖（勾脚易向后倾倒）！",
        facing_tip="站立朝向：面对长边墙壁或桌子站立（与坐站方向呈 90°）。",
    ),
    ACTION_SINGLE_LEG: ActionDefinition(
        stage_order=3,
        code=ACTION_SINGLE_LEG,
        name="动作 3：单腿站立",
        short_name="单腿站立",
        evaluation_focus="静态平衡能力与跌倒风险",
        default_facing=FACING_AWAY_CHAIR,
        target_reps=0,
        target_duration_sec=30,
        auto_finish_on_time=True,
        min_finish_sec=1,
        rest_between_trials_sec=0,
        is_mandatory=False,
        instructions=(
            "1. 侧对墙或桌子站在传感垫中央，按提示抬起非支撑脚离开垫面（约一拳高，不贴支撑腿）。\n"
            "2. 尽量保持，单次最长 30 秒；抬起脚落地自动结束计时（也可手动点击完成）。\n"
            "3. 左/右各 2 次（交替进行，取较好一次）；不能完成单侧或整项可直接跳过。"
        ),
        safety_tip="安全提示：工作人员须站在受试者非扶手一侧近身保护！",
        facing_tip="站立朝向：侧对长边墙壁/桌子，面向传感垫短边。",
    ),
    ACTION_STEPPING: ActionDefinition(
        stage_order=4,
        code=ACTION_STEPPING,
        name="动作 4：原地踏步",
        short_name="原地踏步",
        evaluation_focus="动态平衡、步态节律与左右支撑对称",
        default_facing=FACING_AWAY_CHAIR,
        target_reps=0,
        target_duration_sec=30,
        auto_finish_on_time=True,
        min_finish_sec=10,
        rest_between_trials_sec=30,
        is_mandatory=False,
        instructions=(
            "1. 站在传感垫中央，以平时自然步速原地交替抬脚，脚完全离地即可，无需高抬腿。\n"
            "2. 每次持续 30 秒（10 秒后允许提前完成），建议做 2 遍（间休 30 秒）。\n"
            "3. 感到头晕或疲劳时请立即停止。"
        ),
        safety_tip="安全提示：原地进行无需走动；若双手扶墙可切换为面朝墙站立，不适立即停止。",
        facing_tip="站立朝向：默认侧对长边墙壁（双手扶墙时面向长边墙壁）。",
    ),
}


@dataclass(frozen=True)
class TrialBlueprint:
    trial_order: int
    stage_order: int
    action_code: str
    trial_index: int
    side: str
    label: str
    facing: str
    is_optional: bool
    rest_after_sec: int


def build_session_trial_plan() -> List[TrialBlueprint]:
    """生成 V2.0 标准会话的有序试次列表（共 11 个试次：1 + 2 + 2 + 4 + 2）。"""
    return [
        TrialBlueprint(1, 0, ACTION_QUIET_STAND, 1, SIDE_BOTH, "静立称重（10秒）", FACING_AWAY_CHAIR, False, 0),
        TrialBlueprint(2, 1, ACTION_SIT_TO_STAND, 1, SIDE_BOTH, "坐站起立 · 第 1 遍", FACING_AWAY_CHAIR, False, 60),
        TrialBlueprint(3, 1, ACTION_SIT_TO_STAND, 2, SIDE_BOTH, "坐站起立 · 第 2 遍（可选）", FACING_AWAY_CHAIR, True, 0),
        TrialBlueprint(4, 2, ACTION_HEEL_RAISE, 1, SIDE_BOTH, "提踵 · 第 1 组", FACING_WALL, False, 30),
        TrialBlueprint(5, 2, ACTION_HEEL_RAISE, 2, SIDE_BOTH, "提踵 · 第 2 组（可选）", FACING_WALL, True, 0),
        TrialBlueprint(6, 3, ACTION_SINGLE_LEG, 1, SIDE_LEFT, "单腿站立 · 左脚支撑 第 1 次", FACING_AWAY_CHAIR, False, 0),
        TrialBlueprint(7, 3, ACTION_SINGLE_LEG, 1, SIDE_RIGHT, "单腿站立 · 右脚支撑 第 1 次", FACING_AWAY_CHAIR, False, 0),
        TrialBlueprint(8, 3, ACTION_SINGLE_LEG, 2, SIDE_LEFT, "单腿站立 · 左脚支撑 第 2 次（可选）", FACING_AWAY_CHAIR, True, 0),
        TrialBlueprint(9, 3, ACTION_SINGLE_LEG, 2, SIDE_RIGHT, "单腿站立 · 右脚支撑 第 2 次（可选）", FACING_AWAY_CHAIR, True, 0),
        TrialBlueprint(10, 4, ACTION_STEPPING, 1, SIDE_BOTH, "原地踏步 · 第 1 遍", FACING_AWAY_CHAIR, False, 30),
        TrialBlueprint(11, 4, ACTION_STEPPING, 2, SIDE_BOTH, "原地踏步 · 第 2 遍（可选）", FACING_AWAY_CHAIR, True, 0),
    ]


# ==================== 7 维度满分 100 分固定权重 ====================
DIMENSION_WEIGHTS: Dict[str, Tuple[str, float]] = {
    "lower_limb_strength": ("下肢力量", 25.0),     # 坐站起立 15 + 提踵 10
    "static_balance": ("静态平衡", 20.0),          # 单腿站立 20
    "dynamic_balance": ("动态平衡", 20.0),         # 原地踏步 20
    "gait_rhythm": ("步态节律", 10.0),             # 原地踏步 7 + 提踵 3
    "bilateral_symmetry": ("左右对称", 10.0),      # 4 动作跨动作对称性
    "support_independence": ("支撑依赖", 10.0),    # 基于静立基准的脱手独立性
    "endurance_fatigue": ("耐力疲劳", 5.0),        # 提踵组间衰减 + 坐站/踏步维持
}

assert abs(sum(w for _, w in DIMENSION_WEIGHTS.values()) - 100.0) < 1e-6


# ==================== 普通人参考标准（标准一） ====================
@dataclass(frozen=True)
class NormalReference:
    key: str
    action_code: str
    label: str
    unit: str
    direction: str          # "lower" | "higher" | "range" | "target_50"
    display_text: str       # 报告表格展示的普通人标准范围
    ref_line: float         # 趋势图绿色普通人参考线数值
    low: Optional[float] = None
    high: Optional[float] = None
    clinical_basis: str = ""


NORMAL_REFERENCES: Dict[str, NormalReference] = {
    "total_score": NormalReference(
        key="total_score", action_code="OVERALL", label="综合功能评分", unit="分",
        direction="higher", display_text="≥ 80.0", ref_line=80.0, low=80.0, high=100.0,
        clinical_basis="普通健康中老年下肢功能达标参考线",
    ),
    "sts_total_time": NormalReference(
        key="sts_total_time", action_code=ACTION_SIT_TO_STAND, label="5 次坐站总时间", unit="s",
        direction="lower", display_text="< 12.0", ref_line=12.0, high=12.0,
        clinical_basis="AWGS 2019 参考界值（≥12s 提示躯体功能下降）",
    ),
    "sts_left_ratio": NormalReference(
        key="sts_left_ratio", action_code=ACTION_SIT_TO_STAND, label="起立左侧负重比例", unit="%",
        direction="target_50", display_text="45.0 ~ 55.0", ref_line=50.0, low=45.0, high=55.0,
        clinical_basis="左右双足均衡承重范围",
    ),
    "hr_completion_rate": NormalReference(
        key="hr_completion_rate", action_code=ACTION_HEEL_RAISE, label="足跟离地到位率", unit="%",
        direction="higher", display_text="≥ 90.0", ref_line=90.0, low=90.0,
        clinical_basis="足跟区压力降至接近零计为到位",
    ),
    "hr_rhythm_cv": NormalReference(
        key="hr_rhythm_cv", action_code=ACTION_HEEL_RAISE, label="提踵节律变异(CV)", unit="%",
        direction="lower", display_text="≤ 15.0", ref_line=15.0, high=15.0,
        clinical_basis="节律稳定性参考",
    ),
    "hr_forefoot_left_ratio": NormalReference(
        key="hr_forefoot_left_ratio", action_code=ACTION_HEEL_RAISE, label="前脚掌左侧负重比例", unit="%",
        direction="target_50", display_text="45.0 ~ 55.0", ref_line=50.0, low=45.0, high=55.0,
        clinical_basis="双侧前掌均衡发力参考",
    ),
    "hr_fatigue_drop": NormalReference(
        key="hr_fatigue_drop", action_code=ACTION_HEEL_RAISE, label="组间到位率衰减", unit="%",
        direction="lower", display_text="≤ 10.0", ref_line=10.0, high=10.0,
        clinical_basis="第 2 组相对第 1 组小腿耐力维持参考",
    ),
    "sls_best_left": NormalReference(
        key="sls_best_left", action_code=ACTION_SINGLE_LEG, label="左腿较佳保持时间", unit="s",
        direction="higher", display_text="≥ 5.0（优≥15.0）", ref_line=15.0, low=5.0,
        clinical_basis="Vellas 1997 参考界值（<5s 提示跌倒风险较高）",
    ),
    "sls_best_right": NormalReference(
        key="sls_best_right", action_code=ACTION_SINGLE_LEG, label="右腿较佳保持时间", unit="s",
        direction="higher", display_text="≥ 5.0（优≥15.0）", ref_line=15.0, low=5.0,
        clinical_basis="Vellas 1997 参考界值（<5s 提示跌倒风险较高）",
    ),
    "sls_best_mean": NormalReference(
        key="sls_best_mean", action_code=ACTION_SINGLE_LEG, label="单腿平均保持时间", unit="s",
        direction="higher", display_text="≥ 5.0（优≥15.0）", ref_line=15.0, low=5.0,
        clinical_basis="Vellas 1997 静态平衡参考",
    ),
    "sls_symmetry_ratio": NormalReference(
        key="sls_symmetry_ratio", action_code=ACTION_SINGLE_LEG, label="单腿左右对称比", unit="%",
        direction="higher", display_text="≥ 85.0", ref_line=85.0, low=85.0,
        clinical_basis="左右侧保持时间一致性参考",
    ),
    "step_cadence": NormalReference(
        key="step_cadence", action_code=ACTION_STEPPING, label="原地踏步步频", unit="步/分",
        direction="range", display_text="95.0 ~ 125.0", ref_line=110.0, low=95.0, high=125.0,
        clinical_basis="正常自然步行等效步频范围",
    ),
    "step_double_support_pct": NormalReference(
        key="step_double_support_pct", action_code=ACTION_STEPPING, label="双脚同时着地占比", unit="%",
        direction="lower", display_text="≤ 25.0", ref_line=25.0, high=25.0,
        clinical_basis="动态平衡稳定参考（占比偏高提示平衡下降）",
    ),
    "step_symmetry_error": NormalReference(
        key="step_symmetry_error", action_code=ACTION_STEPPING, label="踏步左右支撑偏差", unit="%",
        direction="lower", display_text="≤ 10.0", ref_line=10.0, high=10.0,
        clinical_basis="左右单脚支撑时间对称参考",
    ),
    "step_rhythm_cv": NormalReference(
        key="step_rhythm_cv", action_code=ACTION_STEPPING, label="踏步节律变异(CV)", unit="%",
        direction="lower", display_text="≤ 8.0", ref_line=8.0, high=8.0,
        clinical_basis="步态周期节律稳定性参考",
    ),
    "avg_support_ratio": NormalReference(
        key="avg_support_ratio", action_code="OVERALL", label="平均手扶支撑比例", unit="%",
        direction="lower", display_text="≤ 5.0（无扶 0%）", ref_line=5.0, high=5.0,
        clinical_basis="基于静立称重体重基准的脱手独立参考",
    ),
}


def score_tier_style(ratio: Optional[float], missing: bool = False) -> Dict[str, str]:
    """
    返回医学人形图与报告表格统一使用的分色等级：
      - 缺失 / 0 分：灰色虚线
      - < 60%：红色（偏弱）
      - 60% ~ 79.9%：橙黄色（待改善）
      - >= 80%：绿色（良好）
    """
    if missing or ratio is None or ratio <= 0.0:
        return {
            "tier": "missing",
            "tier_label": "缺失(0分)",
            "fill": "#e0e0e0",
            "stroke": "#7f8c8d",
            "text_color": "#666666",
            "css_class": "status-missing",
        }
    if ratio < 0.60:
        return {
            "tier": "weak",
            "tier_label": "偏弱",
            "fill": "#dc3545",
            "stroke": "#a71d2a",
            "text_color": "#dc3545",
            "css_class": "abnormal-value",
        }
    if ratio < 0.80:
        return {
            "tier": "moderate",
            "tier_label": "待改善",
            "fill": "#f0ad4e",
            "stroke": "#c87f0a",
            "text_color": "#d48806",
            "css_class": "status-warning",
        }
    return {
        "tier": "good",
        "tier_label": "良好",
        "fill": "#28a745",
        "stroke": "#1e7e34",
        "text_color": "#28a745",
        "css_class": "status-normal",
    }
