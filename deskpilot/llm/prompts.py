"""LLM Prompt 模板（docs/07 §2.1 llm/prompts.py）。

G3/G4 实现时填充：L3 决策 / 任务分解 / 风险判定 / 验证。
"""
from __future__ import annotations

# L3 单次语义理解与决策（OperatorAgent 无 Profile 时；输出供 PerceptionEngine.parse_decision 解析）
# v2.0 缺口 5：新增 {profile_context} 占位符，有 Profile 时注入快捷键/经验路径信息
DECIDE_PROMPT = """你是 Windows 桌面操作专家。根据当前窗口截图与可交互元素列表，
为完成任务目标输出下一步原子动作。

任务目标：{goal}
最近步骤：{history}
可交互元素（name/control_type/shortcut）：{elements}
{profile_context}
可用动作类型：click / click_xy / type_text / press_shortcut / click_menu /
select / toggle / expand / scroll / wait / task_complete / task_failed。

仅输出一个纯 JSON 对象（无 markdown 围栏、无解释文字），格式示例：
{{"type": "press_shortcut", "shortcut": "Ctrl+S", "target": "保存"}}
{{"type": "type_text", "target": "编辑区", "target_control_type": "Edit", "params": {{"text": "Hello"}}}}
{{"type": "click", "target": "确定按钮", "target_element_name": "确定"}}
若任务已完成输出 {{"type": "task_complete", "reason": "..."}}；
无法完成输出 {{"type": "task_failed", "reason": "..."}}。
"""

# 任务分解（ManagerAgent）
DECOMPOSE_PROMPT = """将以下用户任务分解为针对具体 Windows 应用的子任务列表（JSON 数组），
每项包含 target_app 与 current_goal：
用户任务：{request}
"""

# 语义风险判定（Day 8+）
RISK_JUDGE_PROMPT = """判断以下桌面操作的风险等级（low/medium/high/critical）并给出理由（JSON）：
操作：{action}
"""
