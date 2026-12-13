#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
V2.0 双下肢功能动作评估协议、七维度满分 100 分权重、五态定义与参考值（单一事实来源）。

严格对应：
  - 《下肢功能评估_精简动作方案V2.docx》
  - 《评估动作精简说明.docx》
  - 《双下肢功能动作评估软件 评估报告调整建议》V2.0 全部对齐口径
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from mat_profile import FACING_AWAY_CHAIR, FACING_WALL


PROTOCOL_VERSION = "V2.0"

# ==================== 动作代码常量 ====================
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

DYNAMIC_ACTION_ORDER = (
    ACTION_SIT_TO_STAND,
    ACTION_HEEL_RAISE,
    ACTION_SINGLE_LEG,
    ACTION_STEPPING,
)

# ==================== 评估分型常量 (B2) ====================
POP_VITALITY = "VITALITY"
POP_PRE_FRAIL = "PRE_FRAIL"
POP_FRAIL = "FRAIL"
POP_LIMITED = "FUNCTIONALLY_LIMITED"
POP_POST_OP = "POST_OP"

POPULATION_ORDER = (
    POP_VITALITY,
    POP_PRE_FRAIL,
    POP_FRAIL,
    POP_LIMITED,
    POP_POST_OP,
)

POPULATION_LABELS: Dict[str, str] = {
    POP_VITALITY: "活力型",
    POP_PRE_FRAIL: "衰弱前期型",
    POP_FRAIL: "衰弱型",
    POP_LIMITED: "功能受限型",
    POP_POST_OP: "术后人群",
}

POPULATION_BY_LABEL: Dict[str, str] = {v: k for k, v in POPULATION_LABELS.items()}

# 术后患侧常量
AFFECTED_LEFT = "LEFT"
AFFECTED_RIGHT = "RIGHT"
AFFECTED_BOTH = "BOTH"

AFFECTED_SIDE_LABELS: Dict[str, str] = {
    AFFECTED_LEFT: "左侧",
    AFFECTED_RIGHT: "右侧",
    AFFECTED_BOTH: "双侧",
}

# ==================== 五种动作状态定义 (C1) ====================
STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_ATTEMPTED_INCOMPLETE = "attempted_incomplete"
STATUS_SKIPPED = "skipped"
STATUS_NOT_APPLICABLE = "not_applicable"
STATUS_INVALID = "invalid"
STATUS_ABORTED = "aborted"

# 仅“已完成”和“尝试未完成”计入评分与汇总指标
SCORABLE_STATUSES = frozenset({STATUS_COMPLETED, STATUS_ATTEMPTED_INCOMPLETE})
# 无需再等待操作员采集的终结状态
RESOLVED_STATUSES = frozenset({
    STATUS_COMPLETED,
    STATUS_ATTEMPTED_INCOMPLETE,
    STATUS_SKIPPED,
    STATUS_NOT_APPLICABLE,
    STATUS_INVALID,
})

ACTION_STATUS_LABELS: Dict[str, str] = {
    STATUS_PENDING: "待采集",
    STATUS_IN_PROGRESS: "采集中",
    STATUS_COMPLETED: "已完成",
    STATUS_ATTEMPTED_INCOMPLETE: "尝试未完成",
    STATUS_SKIPPED: "跳过",
    STATUS_NOT_APPLICABLE: "不适用",
    STATUS_INVALID: "采集无效",
    STATUS_ABORTED: "已中止",
}

# ==================== 支撑方式常量 (B3) ====================
SUPPORT_NONE = "NONE"
SUPPORT_ONE_HAND = "ONE_HAND"
SUPPORT_TWO_HANDS = "TWO_HANDS"
SUPPORT_CHEST_CROSS = "CHEST_CROSS"
SUPPORT_ONE_HAND_CHAIR = "ONE_HAND_CHAIR"
SUPPORT_TWO_HANDS_CHAIR = "TWO_HANDS_CHAIR"

SUPPORT_LABELS: Dict[str, str] = {
    SUPPORT_NONE: "不扶",
    SUPPORT_ONE_HAND: "单手扶",
    SUPPORT_TWO_HANDS: "双手扶",
    SUPPORT_CHEST_CROSS: "双手交叉胸前",
    SUPPORT_ONE_HAND_CHAIR: "单手扶椅",
    SUPPORT_TWO_HANDS_CHAIR: "双手扶椅",
}

STS_SUPPORT_CHOICES = (SUPPORT_CHEST_CROSS, SUPPORT_ONE_HAND_CHAIR, SUPPORT_TWO_HANDS_CHAIR)
OTHER_SUPPORT_CHOICES = (SUPPORT_NONE, SUPPORT_ONE_HAND, SUPPORT_TWO_HANDS)


def get_support_choices(action_code: str) -> Tuple[str, ...]:
    """按动作类型返回合规的支撑方式选项（B3）。"""
    if action_code == ACTION_SIT_TO_STAND:
        return STS_SUPPORT_CHOICES
    return OTHER_SUPPORT_CHOICES


def normalize_support_mode(action_code: str, mode: Optional[str]) -> str:
    """规范化支撑方式编码，兼容历史 NONE/ONE_HAND/TWO_HANDS 存储。"""
    m = str(mode or "").strip().upper()
    if action_code == ACTION_SIT_TO_STAND:
        mapping = {
            SUPPORT_NONE: SUPPORT_CHEST_CROSS,
            SUPPORT_ONE_HAND: SUPPORT_ONE_HAND_CHAIR,
            SUPPORT_TWO_HANDS: SUPPORT_TWO_HANDS_CHAIR,
        }
        m = mapping.get(m, m)
        return m if m in STS_SUPPORT_CHOICES else SUPPORT_CHEST_CROSS
    mapping = {
        SUPPORT_CHEST_CROSS: SUPPORT_NONE,
        SUPPORT_ONE_HAND_CHAIR: SUPPORT_ONE_HAND,
        SUPPORT_TWO_HANDS_CHAIR: SUPPORT_TWO_HANDS,
    }
    m = mapping.get(m, m)
    return m if m in OTHER_SUPPORT_CHOICES else SUPPORT_NONE


def support_category(mode: Optional[str]) -> str:
    """归类为 'none' / 'one_hand' / 'two_hands' 用于计算与支撑方式匹配的参考值。"""
    m = str(mode or "").upper()
    if m in (SUPPORT_TWO_HANDS, SUPPORT_TWO_HANDS_CHAIR):
        return "two_hands"
    if m in (SUPPORT_ONE_HAND, SUPPORT_ONE_HAND_CHAIR):
        return "one_hand"
    return "none"


def is_unassisted_support(mode: Optional[str]) -> bool:
    """N1：判断是否属于未扶支撑方式（不扶 / 双手交叉胸前），未标定前不计算手扶支撑依赖。"""
    return support_category(mode) == "none"


def support_label(mode: Optional[str]) -> str:
    return SUPPORT_LABELS.get(str(mode or "").upper(), "不扶")


SIDE_BOTH = "BOTH"
SIDE_LEFT = "LEFT"
SIDE_RIGHT = "RIGHT"

SIDE_LABELS = {
    SIDE_BOTH: "双足",
    SIDE_LEFT: "左脚支撑",
    SIDE_RIGHT: "右脚支撑",
}


# ==================== 动作基础定义 ====================
@dataclass(frozen=True)
class ActionDefinition:
    stage_order: int
    code: str
    name: str
    short_name: str
    evaluation_focus: str
    default_facing: str
    target_reps: int             # 目标次数（计时动作设为 0）
    target_duration_sec: int     # 默认标称/上限时长（秒）
    auto_finish_on_time: bool    # 到达上限秒数自动结束
    min_finish_sec: int          # 允许手动提前结束的最短秒数
    rest_between_trials_sec: int # 同动作遍/组间休息倒计时（秒）
    is_mandatory: bool           # 静立称重为必做标定项
    instructions: str
    safety_tip: str
    facing_tip: str


ACTION_DEFINITIONS: Dict[str, ActionDefinition] = {
    ACTION_QUIET_STAND: ActionDefinition(
        stage_order=0,
        code=ACTION_QUIET_STAND,
        name="基准标定：静立称重",
        short_name="静立称重",
        evaluation_focus="建立体重基准（用于计算手扶支撑依赖比例）与双足左右负荷分配",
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
            "3. 不能独立站立时可在双手轻扶下完成，并在下方勾选“双手轻扶标注”。"
        ),
        safety_tip="此环节为体重基准标定（必做，不计入动作总数与风险评级）；衰弱及术后受试者旁须有人保护。",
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
            "1. 坐在短边外靠椅前半部，背部离椅背，双脚平放传感垫上与肩同宽，按分型选择支撑方式。\n"
            "2. 听到“开始”后，以安全的最快速度完全站直再坐下，连续完成 5 次后点击【完成本试次】。\n"
            "3. 未满 5 次按实际完成次数记录（尝试未完成），无需勉强；两遍间休息约 1 分钟。"
        ),
        safety_tip="安全提示：靠椅须靠墙放稳、椅脚不压垫面；衰弱型/功能受限型/术后受试者身旁须有人保护。",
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
        rest_between_trials_sec=60,
        is_mandatory=False,
        instructions=(
            "1. 面对墙或桌子站在传感垫中央，双脚与肩同宽，按分型选择不扶/单手扶/双手扶。\n"
            "2. 缓慢抬起双侧脚跟至最高处，停顿约 1 秒后缓慢放下，连续完成 10 次即可结束。\n"
            "3. 未满 10 次按实际到位次数记录；第 1 组与第 2 组间建议休息约 1 分钟。"
        ),
        safety_tip="安全提示：只做抬脚跟，严禁做抬脚尖（勾脚易向后倾倒）！",
        facing_tip="站立朝向：面对长边墙壁或桌子站立（与坐站方向呈 90°）。",
    ),
    ACTION_SINGLE_LEG: ActionDefinition(
        stage_order=3,
        code=ACTION_SINGLE_LEG,
        name="动作 3：单腿站立",
        short_name="单腿站立",
        evaluation_focus="静态平衡能力与单侧支撑控制",
        default_facing=FACING_AWAY_CHAIR,
        target_reps=0,
        target_duration_sec=10,
        auto_finish_on_time=True,
        min_finish_sec=1,
        rest_between_trials_sec=15,
        is_mandatory=False,
        instructions=(
            "1. 侧对墙或桌子站在传感垫中央，按分型选择支撑方式，踩稳支撑脚并抬起另一侧脚离开垫面（不贴支撑腿）。\n"
            "2. 到达分型设定限时自动结束；中途触地不会自动停表，可重新抬脚继续或点击【完成本试次】提前结束。\n"
            "3. 术后人群须在医生允许患侧完全负重后方可测试，否则请标记为【不适用】。"
        ),
        safety_tip="安全提示：工作人员须站在受试者非扶手一侧近身保护！功能受限型默认不适用（不做）。",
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
            "2. 达到设定时长自动结束（功能受限型满 15 秒即可提前完成）。\n"
            "3. 感到头晕或疲劳时请立即停止。"
        ),
        safety_tip="安全提示：原地进行无需走动；若双手扶墙可切换为面向长边墙壁站立，不适立即停止。",
        facing_tip="站立朝向：默认侧对长边墙壁（双手扶墙时面向长边墙壁）。",
    ),
}


# ==================== V2.0 四类分型 + 术后人群默认动作协议 (附表 & B2-B5) ====================
@dataclass(frozen=True)
class PopulationActionRule:
    enabled: bool
    default_support: str
    trials: int               # 坐站/踏步为遍数，提踵为组数，单腿为每侧次数
    target_reps: int          # 坐站=5，提踵=10，计时动作=0
    duration_sec: int         # 单腿=上限秒数(30/10/0)，踏步=30，静立=10，坐站/提踵=180
    min_finish_sec: int       # 允许手动提前完成的最小秒数
    rest_sec: int             # 同动作多遍/组间建议休息秒数
    allow_assisted_baseline: bool = False  # 仅静立称重：是否默认提示允许双手轻扶


DEFAULT_POPULATION_PROTOCOLS: Dict[str, Dict[str, PopulationActionRule]] = {
    POP_VITALITY: {
        ACTION_QUIET_STAND: PopulationActionRule(True, SUPPORT_NONE, 1, 0, 10, 5, 0, False),
        ACTION_SIT_TO_STAND: PopulationActionRule(True, SUPPORT_CHEST_CROSS, 2, 5, 180, 3, 60),
        ACTION_HEEL_RAISE: PopulationActionRule(True, SUPPORT_NONE, 2, 10, 180, 3, 60),
        ACTION_SINGLE_LEG: PopulationActionRule(True, SUPPORT_NONE, 2, 0, 30, 1, 15),
        ACTION_STEPPING: PopulationActionRule(True, SUPPORT_NONE, 2, 0, 30, 10, 30),
    },
    POP_PRE_FRAIL: {
        ACTION_QUIET_STAND: PopulationActionRule(True, SUPPORT_NONE, 1, 0, 10, 5, 0, False),
        ACTION_SIT_TO_STAND: PopulationActionRule(True, SUPPORT_CHEST_CROSS, 2, 5, 180, 3, 60),
        ACTION_HEEL_RAISE: PopulationActionRule(True, SUPPORT_ONE_HAND, 2, 10, 180, 3, 60),
        ACTION_SINGLE_LEG: PopulationActionRule(True, SUPPORT_ONE_HAND, 2, 0, 10, 1, 15),
        ACTION_STEPPING: PopulationActionRule(True, SUPPORT_ONE_HAND, 2, 0, 30, 10, 30),
    },
    POP_FRAIL: {
        ACTION_QUIET_STAND: PopulationActionRule(True, SUPPORT_NONE, 1, 0, 10, 5, 0, False),
        ACTION_SIT_TO_STAND: PopulationActionRule(True, SUPPORT_ONE_HAND_CHAIR, 2, 5, 180, 3, 60),
        ACTION_HEEL_RAISE: PopulationActionRule(True, SUPPORT_TWO_HANDS, 2, 10, 180, 3, 60),
        ACTION_SINGLE_LEG: PopulationActionRule(True, SUPPORT_ONE_HAND, 2, 0, 10, 1, 15),
        ACTION_STEPPING: PopulationActionRule(True, SUPPORT_ONE_HAND, 2, 0, 30, 10, 30),
    },
    POP_LIMITED: {
        ACTION_QUIET_STAND: PopulationActionRule(True, SUPPORT_NONE, 1, 0, 10, 5, 0, True),
        ACTION_SIT_TO_STAND: PopulationActionRule(True, SUPPORT_TWO_HANDS_CHAIR, 2, 5, 180, 3, 60),
        ACTION_HEEL_RAISE: PopulationActionRule(True, SUPPORT_TWO_HANDS, 1, 10, 180, 3, 0),
        ACTION_SINGLE_LEG: PopulationActionRule(False, SUPPORT_TWO_HANDS, 1, 0, 0, 1, 0),
        ACTION_STEPPING: PopulationActionRule(True, SUPPORT_TWO_HANDS, 2, 0, 30, 15, 30),
    },
    POP_POST_OP: {
        ACTION_QUIET_STAND: PopulationActionRule(True, SUPPORT_NONE, 1, 0, 10, 5, 0, True),
        ACTION_SIT_TO_STAND: PopulationActionRule(True, SUPPORT_TWO_HANDS_CHAIR, 2, 5, 180, 3, 60),
        ACTION_HEEL_RAISE: PopulationActionRule(True, SUPPORT_TWO_HANDS, 2, 10, 180, 3, 60),
        # 安全默认：术后人群仅在医生允许患侧完全负重后，于评估前确认勾选启用单腿站立
        ACTION_SINGLE_LEG: PopulationActionRule(False, SUPPORT_ONE_HAND, 2, 0, 10, 1, 15),
        ACTION_STEPPING: PopulationActionRule(True, SUPPORT_TWO_HANDS, 2, 0, 30, 10, 30),
    },
}


def get_population_label(pop_type: Optional[str]) -> str:
    return POPULATION_LABELS.get(str(pop_type or "").upper(), "衰弱型")


def normalize_population_type(pop_type: Optional[str]) -> str:
    p = str(pop_type or "").strip()
    if p in POPULATION_LABELS:
        return p
    if p in POPULATION_BY_LABEL:
        return POPULATION_BY_LABEL[p]
    return POP_FRAIL


@dataclass(frozen=True)
class TrialBlueprint:
    trial_order: int
    stage_order: int
    action_code: str
    trial_index: int
    side: str
    label: str
    facing: str
    support_mode: str
    target_reps: int
    target_duration_sec: int
    min_finish_sec: int
    is_optional: bool
    is_applicable: bool
    initial_status: str
    rest_after_sec: int


def build_session_trial_plan(
    population_type: str = POP_FRAIL,
    protocol_overrides: Optional[Dict[str, PopulationActionRule]] = None,
    sls_applicable: Optional[bool] = None,
) -> List[TrialBlueprint]:
    """
    生成 V2.0 分型化有序试次计划（静立称重 → 坐站 → 提踵 → 单腿左/右 → 原地踏步）。
    若单腿站立不适用（功能受限型或术后医嘱禁用），仍生成标为 not_applicable 的占位试次以便报告清晰展示“不适用”。
    """
    pop = normalize_population_type(population_type)
    rules = protocol_overrides or DEFAULT_POPULATION_PROTOCOLS[pop]
    plan: List[TrialBlueprint] = []
    order = 1

    # 0. 静立称重（基准标定）
    qr = rules[ACTION_QUIET_STAND]
    q_def = ACTION_DEFINITIONS[ACTION_QUIET_STAND]
    plan.append(TrialBlueprint(
        trial_order=order,
        stage_order=0,
        action_code=ACTION_QUIET_STAND,
        trial_index=1,
        side=SIDE_BOTH,
        label=f"静立称重（{qr.duration_sec}秒·基准标定）",
        facing=q_def.default_facing,
        support_mode=SUPPORT_NONE,
        target_reps=0,
        target_duration_sec=qr.duration_sec,
        min_finish_sec=qr.min_finish_sec,
        is_optional=False,
        is_applicable=True,
        initial_status=STATUS_PENDING,
        rest_after_sec=0,
    ))
    order += 1

    # 1. 坐站起立（5次 × N遍）
    sr = rules[ACTION_SIT_TO_STAND]
    s_def = ACTION_DEFINITIONS[ACTION_SIT_TO_STAND]
    s_sup = normalize_support_mode(ACTION_SIT_TO_STAND, sr.default_support)
    s_app = bool(sr.enabled)
    for idx in range(1, max(1, sr.trials) + 1):
        suffix = f" · 第{idx}遍" if sr.trials > 1 else ""
        plan.append(TrialBlueprint(
            trial_order=order,
            stage_order=1,
            action_code=ACTION_SIT_TO_STAND,
            trial_index=idx,
            side=SIDE_BOTH,
            label=f"坐站起立（{sr.target_reps}次{suffix}）",
            facing=s_def.default_facing,
            support_mode=s_sup,
            target_reps=sr.target_reps,
            target_duration_sec=sr.duration_sec,
            min_finish_sec=sr.min_finish_sec,
            is_optional=(idx > 1 and pop == POP_LIMITED),
            is_applicable=s_app,
            initial_status=STATUS_PENDING if s_app else STATUS_NOT_APPLICABLE,
            rest_after_sec=(sr.rest_sec if idx < sr.trials else 0),
        ))
        order += 1

    # 2. 提踵（10次 × N组）
    hr = rules[ACTION_HEEL_RAISE]
    h_def = ACTION_DEFINITIONS[ACTION_HEEL_RAISE]
    h_sup = normalize_support_mode(ACTION_HEEL_RAISE, hr.default_support)
    h_app = bool(hr.enabled)
    for idx in range(1, max(1, hr.trials) + 1):
        suffix = f" · 第{idx}组" if hr.trials > 1 else ""
        plan.append(TrialBlueprint(
            trial_order=order,
            stage_order=2,
            action_code=ACTION_HEEL_RAISE,
            trial_index=idx,
            side=SIDE_BOTH,
            label=f"提踵（{hr.target_reps}次{suffix}）",
            facing=h_def.default_facing,
            support_mode=h_sup,
            target_reps=hr.target_reps,
            target_duration_sec=hr.duration_sec,
            min_finish_sec=hr.min_finish_sec,
            is_optional=False,
            is_applicable=h_app,
            initial_status=STATUS_PENDING if h_app else STATUS_NOT_APPLICABLE,
            rest_after_sec=(hr.rest_sec if idx < hr.trials else 0),
        ))
        order += 1

    # 3. 单腿站立（左/右各 N 次，功能受限型或医嘱禁用则标为不适用）
    slr = rules[ACTION_SINGLE_LEG]
    sl_def = ACTION_DEFINITIONS[ACTION_SINGLE_LEG]
    sl_sup = normalize_support_mode(ACTION_SINGLE_LEG, slr.default_support)
    sl_app = bool(slr.enabled) if sls_applicable is None else bool(sls_applicable)
    if not sl_app:
        for side, side_txt in ((SIDE_LEFT, "左脚支撑（抬起右脚）"), (SIDE_RIGHT, "右脚支撑（抬起左脚）")):
            plan.append(TrialBlueprint(
                trial_order=order,
                stage_order=3,
                action_code=ACTION_SINGLE_LEG,
                trial_index=1,
                side=side,
                label=f"单腿站立 · {side_txt}",
                facing=sl_def.default_facing,
                support_mode=sl_sup,
                target_reps=0,
                target_duration_sec=0,
                min_finish_sec=1,
                is_optional=True,
                is_applicable=False,
                initial_status=STATUS_NOT_APPLICABLE,
                rest_after_sec=0,
            ))
            order += 1
    else:
        n_sls = max(1, slr.trials)
        for idx in range(1, n_sls + 1):
            idx_suffix = f"第{idx}次" if n_sls > 1 else ""
            for side, side_txt in ((SIDE_LEFT, "左脚支撑（抬起右脚）"), (SIDE_RIGHT, "右脚支撑（抬起左脚）")):
                lbl_tail = f" · {idx_suffix}" if idx_suffix else ""
                plan.append(TrialBlueprint(
                    trial_order=order,
                    stage_order=3,
                    action_code=ACTION_SINGLE_LEG,
                    trial_index=idx,
                    side=side,
                    label=f"单腿站立 · {side_txt}{lbl_tail}",
                    facing=sl_def.default_facing,
                    support_mode=sl_sup,
                    target_reps=0,
                    target_duration_sec=max(5, slr.duration_sec or 10),
                    min_finish_sec=slr.min_finish_sec,
                    is_optional=False,
                    is_applicable=True,
                    initial_status=STATUS_PENDING,
                    rest_after_sec=slr.rest_sec if (side == SIDE_RIGHT and idx < n_sls) else 0,
                ))
                order += 1

    # 4. 原地踏步（duration_sec × N遍）
    str_r = rules[ACTION_STEPPING]
    st_def = ACTION_DEFINITIONS[ACTION_STEPPING]
    st_sup = normalize_support_mode(ACTION_STEPPING, str_r.default_support)
    st_facing = FACING_WALL if st_sup == SUPPORT_TWO_HANDS else st_def.default_facing
    st_app = bool(str_r.enabled)
    for idx in range(1, max(1, str_r.trials) + 1):
        suffix = f" · 第{idx}遍" if str_r.trials > 1 else ""
        plan.append(TrialBlueprint(
            trial_order=order,
            stage_order=4,
            action_code=ACTION_STEPPING,
            trial_index=idx,
            side=SIDE_BOTH,
            label=f"原地踏步（{str_r.duration_sec}秒{suffix}）",
            facing=st_facing,
            support_mode=st_sup,
            target_reps=0,
            target_duration_sec=str_r.duration_sec,
            min_finish_sec=str_r.min_finish_sec,
            is_optional=(idx > 1 and pop == POP_LIMITED),
            is_applicable=st_app,
            initial_status=STATUS_PENDING if st_app else STATUS_NOT_APPLICABLE,
            rest_after_sec=(str_r.rest_sec if idx < str_r.trials else 0),
        ))
        order += 1

    return plan


# ==================== 七维度满分 100 分唯一权重 (C2) ====================
DIMENSION_WEIGHTS: Dict[str, Tuple[str, float]] = {
    "lower_limb_strength": ("下肢力量", 25.0),     # 坐站起立 15 + 提踵 10
    "static_balance": ("静态平衡", 20.0),          # 单腿站立 20
    "dynamic_balance": ("动态平衡", 20.0),         # 原地踏步 20
    "gait_rhythm": ("步态节律", 10.0),             # 原地踏步 7 + 提踵 3
    "bilateral_symmetry": ("左右对称", 10.0),      # 4 动作跨动作对称性
    "support_independence": ("支撑依赖", 10.0),    # 基于静立基准的脱手独立性
    "endurance_fatigue": ("耐力疲劳", 5.0),        # 提踵组间变化 + 坐站/踏步维持
}

assert abs(sum(w for _, w in DIMENSION_WEIGHTS.values()) - 100.0) < 1e-6


# ==================== 参考值定义（含文献出处与暂定标注 C6 & C3） ====================
@dataclass(frozen=True)
class NormalReference:
    key: str
    action_code: str
    label: str
    unit: str
    direction: str          # "lower" | "higher" | "range" | "target_50"
    display_text: str       # 报告表格展示的参考范围
    ref_line: float         # 趋势图参考线数值
    low: Optional[float] = None
    high: Optional[float] = None
    clinical_basis: str = ""
    source_note: str = "暂定参考值，待临床确认"
    is_provisional: bool = True


NORMAL_REFERENCES: Dict[str, NormalReference] = {
    "total_score": NormalReference(
        key="total_score", action_code="OVERALL", label="综合功能评分", unit="分",
        direction="higher", display_text="≥ 80.0", ref_line=80.0, low=80.0, high=100.0,
        clinical_basis="下肢功能良好参考线",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "sts_total_time": NormalReference(
        key="sts_total_time", action_code=ACTION_SIT_TO_STAND, label="5 次坐站总时间", unit="s",
        direction="lower", display_text="< 12.0", ref_line=12.0, high=12.0,
        clinical_basis="五次坐站 ≥12s 提示躯体功能下降",
        source_note="AWGS 2019", is_provisional=False,
    ),
    "sts_left_ratio": NormalReference(
        key="sts_left_ratio", action_code=ACTION_SIT_TO_STAND, label="起立左侧负重比例", unit="%",
        direction="target_50", display_text="45.0 ~ 55.0", ref_line=50.0, low=45.0, high=55.0,
        clinical_basis="左右双足均衡承重范围",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "hr_completion_rate": NormalReference(
        key="hr_completion_rate", action_code=ACTION_HEEL_RAISE, label="足跟离地到位率", unit="%",
        direction="higher", display_text="≥ 90.0", ref_line=90.0, low=90.0,
        clinical_basis="足跟区压力降至接近零计为到位",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "hr_rhythm_cv": NormalReference(
        key="hr_rhythm_cv", action_code=ACTION_HEEL_RAISE, label="提踵节律变异(CV)", unit="%",
        direction="lower", display_text="≤ 15.0", ref_line=15.0, high=15.0,
        clinical_basis="提踵节律稳定性参考",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "hr_forefoot_left_ratio": NormalReference(
        key="hr_forefoot_left_ratio", action_code=ACTION_HEEL_RAISE, label="前脚掌左侧负重比例", unit="%",
        direction="target_50", display_text="45.0 ~ 55.0", ref_line=50.0, low=45.0, high=55.0,
        clinical_basis="双侧前掌均衡发力参考",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "hr_fatigue_drop": NormalReference(
        key="hr_fatigue_drop", action_code=ACTION_HEEL_RAISE, label="第 2 组较第 1 组到位率变化", unit="%",
        direction="lower", display_text="≤ 10.0（衰减）", ref_line=10.0, high=10.0,
        clinical_basis="第2组相对第1组小腿耐力维持参考（衰减幅度）",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "sls_best_left": NormalReference(
        key="sls_best_left", action_code=ACTION_SINGLE_LEG, label="左腿较佳保持时间", unit="s",
        direction="higher", display_text="≥ 5.0", ref_line=5.0, low=5.0,
        clinical_basis="单腿站立 <5s 提示静态平衡偏弱",
        source_note="Vellas 1997", is_provisional=False,
    ),
    "sls_best_right": NormalReference(
        key="sls_best_right", action_code=ACTION_SINGLE_LEG, label="右腿较佳保持时间", unit="s",
        direction="higher", display_text="≥ 5.0", ref_line=5.0, low=5.0,
        clinical_basis="单腿站立 <5s 提示静态平衡偏弱",
        source_note="Vellas 1997", is_provisional=False,
    ),
    "sls_best_mean": NormalReference(
        key="sls_best_mean", action_code=ACTION_SINGLE_LEG, label="单腿平均保持时间", unit="s",
        direction="higher", display_text="≥ 5.0", ref_line=5.0, low=5.0,
        clinical_basis="单腿站立静态平衡警戒线",
        source_note="Vellas 1997", is_provisional=False,
    ),
    "sls_symmetry_ratio": NormalReference(
        key="sls_symmetry_ratio", action_code=ACTION_SINGLE_LEG, label="单腿左右对称比", unit="%",
        direction="higher", display_text="≥ 85.0", ref_line=85.0, low=85.0,
        clinical_basis="左右侧保持时间一致性参考",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "step_cadence": NormalReference(
        key="step_cadence", action_code=ACTION_STEPPING, label="原地踏步步频", unit="步/分",
        direction="range", display_text="95.0 ~ 125.0", ref_line=110.0, low=95.0, high=125.0,
        clinical_basis="借用自然行走步频参考区间（原地踏步通常偏慢）",
        source_note="借用行走参考值，待临床标定", is_provisional=True,
    ),
    "step_double_support_pct": NormalReference(
        key="step_double_support_pct", action_code=ACTION_STEPPING, label="双脚同时着地占比", unit="%",
        direction="lower", display_text="≤ 25.0", ref_line=25.0, high=25.0,
        clinical_basis="借用行走双支撑占比参考（占比偏高提示动态重心转换偏保守）",
        source_note="借用行走参考值，待临床标定", is_provisional=True,
    ),
    "step_symmetry_error": NormalReference(
        key="step_symmetry_error", action_code=ACTION_STEPPING, label="踏步左右支撑偏差", unit="%",
        direction="lower", display_text="≤ 10.0", ref_line=10.0, high=10.0,
        clinical_basis="左右单脚支撑时间对称参考",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "step_rhythm_cv": NormalReference(
        key="step_rhythm_cv", action_code=ACTION_STEPPING, label="踏步节律变异(CV)", unit="%",
        direction="lower", display_text="≤ 8.0", ref_line=8.0, high=8.0,
        clinical_basis="步态周期节律稳定性参考",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "avg_support_ratio": NormalReference(
        key="avg_support_ratio", action_code="OVERALL", label="平均手扶支撑依赖度", unit="%",
        direction="lower", display_text="≤ 5.0（不扶期望接近0%）", ref_line=5.0, high=5.0,
        clinical_basis="基于静立体重基准的手扶分担体重比例",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "support_ratio_none": NormalReference(
        key="support_ratio_none", action_code="OVERALL", label="支撑依赖度（不扶/交叉胸前）", unit="%",
        direction="lower", display_text="≤ 5.0（期望接近 0%）", ref_line=5.0, high=5.0,
        clinical_basis="无支撑动作手扶分担上限",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "support_ratio_one_hand": NormalReference(
        key="support_ratio_one_hand", action_code="OVERALL", label="支撑依赖度（单手扶）", unit="%",
        direction="lower", display_text="≤ 25.0", ref_line=25.0, high=25.0,
        clinical_basis="单手扶动作手扶分担参考上限",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
    "support_ratio_two_hands": NormalReference(
        key="support_ratio_two_hands", action_code="OVERALL", label="支撑依赖度（双手扶）", unit="%",
        direction="lower", display_text="≤ 45.0", ref_line=45.0, high=45.0,
        clinical_basis="双手扶动作手扶分担参考上限",
        source_note="暂定参考值，待临床确认", is_provisional=True,
    ),
}


def format_reference_display(ref: NormalReference, sls_cap_sec: Optional[int] = None) -> str:
    """格式化带可选单腿上限标注的参考值文本。"""
    if ref.key in ("sls_best_left", "sls_best_right", "sls_best_mean") and sls_cap_sec and sls_cap_sec > 0:
        return f"≥ {ref.low:.1f}（上限 {int(sls_cap_sec)}s）"
    return ref.display_text


# ==================== 全报告统一分色与等级标签 (C4) ====================
TIER_LABELS_CN: Dict[str, str] = {
    "good": "良好",
    "moderate": "待改善",
    "weak": "偏弱",
    "missing": "未评估",
    "not_applicable": "不适用",
    "invalid": "采集无效",
}


def score_tier_style(
    ratio: Optional[float],
    missing: bool = False,
    status: Optional[str] = None,
) -> Dict[str, str]:
    """
    返回全报告统一使用的四档/六态分色与等级标签：
      - not_applicable: 不适用
      - invalid: 采集无效
      - missing / skipped: 未评估
      - < 60%: 偏弱
      - 60% ~ 79.9%: 待改善
      - >= 80%: 良好
    """
    if status == STATUS_NOT_APPLICABLE:
        return {
            "tier": "not_applicable",
            "tier_label": "不适用",
            "fill": "#eceff1",
            "stroke": "#90a4ae",
            "text_color": "#546e7a",
            "css_class": "status-missing",
        }
    if status == STATUS_INVALID:
        return {
            "tier": "invalid",
            "tier_label": "采集无效",
            "fill": "#f8d7da",
            "stroke": "#842029",
            "text_color": "#842029",
            "css_class": "abnormal-value",
        }
    if missing or ratio is None or status == STATUS_SKIPPED:
        return {
            "tier": "missing",
            "tier_label": "未评估",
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
