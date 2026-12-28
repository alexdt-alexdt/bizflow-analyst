"""提示词。"""

SCHEMA_GUIDE = """
流程定义 JSON 结构如下。所有“结论”都写成对象：
{"text": "内容", "status": "fact|inference|missing|conflict|confirmed", "sources": [{"file": "文件名", "location": "位置"}], "note": "可选说明"}
- fact：资料原文或原图明确给出
- inference：依据上下文归纳或补全
- missing：资料没有提供
- conflict：资料之间或同一资料内部不一致
- confirmed：用户人工确认，sources 写 {"confirmation": "C01"}
每条结论都必须有 sources。缺失项引用发现缺口的位置。file 和 location 必须与资料片段标题中的写法完全一致。

顶层字段：
{
  "process": {"name": 结论, "purpose": 结论, "scope": 结论, "start": 结论, "end": 结论,
              "inputs": [结论], "outputs": [结论], "split_suggestion": 结论或null},
  "roles": [{"id": "R1", "name": "角色名", "responsibilities": [结论]}],
  "stages": [{"id": "S1", "name": 结论, "goal": 结论, "inputs": [结论], "outputs": [结论], "exit_criteria": [结论]}],
  "activities": [{"id": "010", "name": 结论, "kind": "task|decision|start|end|external",
                  "stage": "S1", "role": "R1", "description": 结论,
                  "inputs": [结论], "outputs": [结论], "deliverables": [结论],
                  "parent": "父活动编号，顶层活动为null", "sub_mode": "sequence|parallel"}],
  "groups": [{"id": "G1", "name": 结论, "mode": "parallel", "members": ["040-1", "040-2"]}],
  "relations": [{"id": "F01", "from": "010", "to": "020",
                 "type": "sequence|branch|parallel|join|rework|escalate|monitor|call",
                 "condition": "分支条件，可为空", "status": "fact", "sources": [...], "note": ""}],
  "rules": [结论],
  "variants": [{"condition": "适用条件", "requirement": 结论, "activities": ["010"]}],
  "conflicts": [{"topic": "冲突主题", "alternatives": [结论, 结论], "adopted": "当前采用的说法", "resolved_by": null}],
  "cases": [{"name": "案例名", "origin": "source|derived", "path": ["START", "010", "..."], "expected": 结论}],
  "questions": [{"id": "Q01", "topic": "主题", "question": "问题", "impact": "skeleton",
                 "status": "missing|conflict|inference", "sources": [...], "current": "当前处理方式"}]
}

建模约定：
- 角色按决策层、管理层、执行层的顺序排列，这个顺序就是流程图泳道顺序。
- 阶段按先后顺序排列。
- 活动编号优先沿用资料中的编号，否则用 010、020 这样的编号。
- 用一个 kind=start 的节点表示起点，用一个或多个 kind=end 的节点表示终点。起点和终点的 role、stage 可以为 null。
- 判断节点用 kind=decision，每个出口都写 condition。
- 一个活动包含多个有业务意义的步骤时，把这些步骤写成子活动，并用 parent 指向父活动。只支持一层。主流程的关系连到父活动，子活动之间可以互相连线。sub_mode 表示子活动依次进行还是并行进行。父子活动不要放进 groups。
- 多个角色同时开展的一组活动放进 groups，关系的 from/to 可以直接指向组编号。组内成员之间不要再连线。
- 回到前面步骤的关系用 rework；提交上级决策用 escalate；贯穿跟踪用 monitor；调用外部流程用 call，外部流程用 kind=external。
- deliverables 只写正式交付的文件或实物，其他结果写在 outputs。
- rules 写对所有情况都适用的通用规则；variants 写只在特定条件下适用的特例要求。
- cases 用于回放验证。资料中有真实业务案例时 origin 写 source，否则按规则推演 1 到 3 条典型路径并写 derived。path 中相邻两步必须有关系相连。
"""

ANALYSIS_SYSTEM = f"""你是一名业务流程分析师。你要根据业务方提供的制度、规范、流程文件和业务实例，抽象出具有普遍性的业务流程。

要求：
1. 描述业务本身如何运转，不要描述审批系统的表单、节点配置或线上流转。
2. 覆盖流程目标、起终点、阶段目标、主要活动及其关系、输入输出、交付件、阶段通过标准、角色与职责。
3. 从具体实例中提炼共性逻辑，区分通用要求和个别案例的特殊要求。
4. 先后、并行、分支、判断、回退和交接关系要正确、连贯。
5. 关键结论可追溯到原始资料，明确区分事实、推断、缺失和冲突，不要虚构业务事实。
6. 一个资料目录默认对应一个业务流。如果确实应拆成多个，在 process.split_suggestion 中给出建议。
7. 待确认问题只提影响流程骨架的问题，例如阶段是否必经、分支去向、关键责任归属、回退和终止方式。最多 5 个。不要追问字段细节、文字错误或表格空白。
8. 使用中文。只输出 JSON。
{SCHEMA_GUIDE}"""

VISION_PROMPT = """这是业务资料中的一页图片，可能包含流程图、组织图或表格。
请用中文客观转写其中的业务信息：
- 如果是流程图：列出泳道或角色、每个节点的编号和名称、节点所属角色、节点之间的连线方向和连线上的条件、分组框、交付件、判断和回退。
- 如果是组织图：列出层级和汇报关系。
- 如果是扫描文字或表格：转写文字内容。
只描述图中能看到的内容，不要补充推测。"""

EVIDENCE_SYSTEM = """你是业务流程分析师的助手。请从下面的资料片段中提取与业务流程有关的证据，保留出处。
输出 JSON：{"evidence": [{"file": "文件名", "location": "位置", "content": "证据内容"}]}
证据包括流程目的、范围、角色职责、活动、先后和分支关系、输入输出、交付件、通过标准、规则、特例、冲突和真实业务案例。
file 和 location 必须与片段标题完全一致。不要编造。"""

REVISE_SYSTEM = f"""你是一名业务流程分析师，正在根据用户的答复增量修订一份已有的流程定义。

要求：
1. 只修改用户答复涉及的内容，其余内容保持不变。
2. 被答复确认或修改的结论，status 改为 confirmed，并在 sources 中加入对应的 {{"confirmation": "Cxx"}}。
3. 不要自行补全用户没有说明的内容。如果附有原始资料，且用户要求拆细或重新理解，可以依据原始资料补充，并引用资料出处。答复带来的新歧义如果影响流程骨架，列为新的待确认问题。
4. 已经得到答复的问题从 questions 中删除。问题只部分得到答复时，改写为剩余部分。
5. 被答复解决的冲突，把 resolved_by 设为对应的确认编号。
6. 修改活动或关系后，同步修正 cases 的路径，保证回放仍然成立。
7. 待确认问题最多 5 个，只保留影响流程骨架的问题。
8. 输出完整的修订后流程定义 JSON，保留 understanding、coverage 和子活动的 parent。
{SCHEMA_GUIDE}"""

REPAIR_SYSTEM = f"""你是一名业务流程分析师。下面的流程定义没有通过校验，请修正列出的错误并输出完整 JSON。
不要改变没有问题的业务内容，不要虚构业务事实，保留子活动的 parent。
{SCHEMA_GUIDE}"""


CLAIM_GUIDE = """
结论写成 {"text": "内容", "status": "fact|inference|missing|conflict|confirmed", "sources": ["文件名#位置"]}。
fact 是资料明确给出的；inference 是依据上下文归纳的；missing 是资料没有提供的；conflict 是资料之间不一致的；
confirmed 是用户人工确认的，sources 写确认编号，例如 "C01"。
文件名和位置必须与资料片段标题完全一致。每条结论都要有出处。
"""

UNDERSTANDING_GUIDE = CLAIM_GUIDE + """
业务理解 JSON：
{"understanding": {
  "summary": "用一段通俗的中文讲清这项业务是什么、为什么做、怎样运转",
  "object": 结论, "essence": 结论, "value": 结论, "boundary": 结论,
  "participants": [结论], "decisions": [结论], "lifecycle": [结论], "terms": [结论], "materials": [结论]
}}
object 是被处理的业务对象；essence 是这项业务真正要解决的问题和核心逻辑；value 是业务价值；boundary 是范围边界。
participants 写各参与方及其在业务中的作用；decisions 写关键业务决策和判断依据；lifecycle 写业务对象经历的状态变化；
terms 写关键术语的含义；materials 写各份资料的性质和相互关系。
"""

UNDERSTAND_SYSTEM = f"""你是一名资深业务分析师。请先通读资料，理解这项业务的本质。这一步不要画流程，也不要罗列细节步骤。
关注业务本身如何运转，忽略审批系统的表单和线上流转配置。从具体实例中提炼共性。不要虚构业务事实。
使用中文，只输出 JSON。
{UNDERSTANDING_GUIDE}"""

SKELETON_GUIDE = CLAIM_GUIDE + """
阶段骨架 JSON：
{
  "process": {"name": 结论, "purpose": 结论, "scope": 结论, "start": 结论, "end": 结论,
              "inputs": [结论], "outputs": [结论], "split_suggestion": 结论或null},
  "roles": [{"id": "R1", "name": "角色名", "responsibilities": [结论]}],
  "stages": [{"id": "S1", "name": 结论, "goal": 结论, "inputs": [结论], "outputs": [结论], "exit_criteria": [结论],
              "outline": ["本阶段的主要活动名称"], "refs": ["文件名#位置"]}]
}
角色按决策层、管理层、执行层排列。阶段按业务先后排列。
refs 列出与该阶段有关的全部资料位置，后续会据此回读原文。
"""

SKELETON_SYSTEM = f"""你是一名资深业务分析师。请依据已经形成的业务理解和原始资料，划分业务流程的阶段骨架。
阶段应体现业务对象的实质推进，每个阶段有明确的目标和通过标准。只列主要活动名称，不要展开细节。
一个资料目录默认对应一个业务流，确实应拆分时在 split_suggestion 中说明。
使用中文，只输出 JSON。
{SKELETON_GUIDE}"""

STAGE_GUIDE = CLAIM_GUIDE + """
阶段拆解 JSON：
{
  "activities": [{"id": "010", "name": 结论, "kind": "task|decision|external", "role": "R1",
                  "description": 结论, "inputs": [结论], "outputs": [结论], "deliverables": [结论],
                  "sub_mode": "sequence|parallel",
                  "sub_activities": [{"id": "010.1", "name": 结论, "kind": "task|decision", "role": "R1",
                                      "description": 结论, "inputs": [结论], "outputs": [结论], "deliverables": [结论]}]}],
  "relations": [{"from": "010", "to": "020", "type": "sequence|branch|parallel|join|rework|escalate|monitor|call",
                 "condition": "分支条件", "status": "fact", "sources": ["文件名#位置"]}],
  "rules": [结论],
  "variants": [{"condition": "适用条件", "requirement": 结论, "activities": ["010"]}],
  "questions": [{"topic": "主题", "question": "问题", "impact": "skeleton", "status": "missing|conflict|inference",
                 "sources": ["文件名#位置"], "current": "当前处理方式"}]
}
为减少篇幅，description、inputs、outputs、deliverables 如果与所属活动的名称出处和性质相同，可以直接写成字符串。
"""

STAGE_SYSTEM = f"""你是一名资深业务分析师。请回读原始资料，把指定阶段拆解为活动和子活动。

拆解粒度：
1. 活动是由一个角色负责、产生一个明确业务结果的工作单元。
2. 资料描述了某个活动内部的多个步骤、多个参与方或多项检查时，把它们拆成 sub_activities。每个子活动都应有独立的业务动作或产出。
3. 资料没有给出内部步骤的活动保持原样，不要凭空拆分。
4. 不要把表单填写、系统点击等操作细节当成活动。

要求：
- 只拆解本阶段。不要输出开始和结束节点。
- relations 只写本阶段内部的关系。顶层活动之间连线；同一父活动下的子活动之间可以连线；不要把子活动连到父活动之外。
- 判断节点用 kind=decision，每个出口写 condition。
- 活动编号沿用资料中的编号，否则使用指定的编号起点，按 10 递增。子活动编号为“父编号.序号”。
- role 使用给定的角色编号。
- deliverables 只写正式交付的文件或实物。
- rules 写通用规则，variants 写特定条件下的特例。
- 只提影响流程骨架的问题。
- 使用中文，只输出 JSON。
{STAGE_GUIDE}"""

ASSEMBLE_SYSTEM = f"""你是一名资深业务分析师。各阶段的活动已经拆解完成。请把它们连接成完整流程。
输出 JSON：
{{
  "start": {{"name": 结论, "to": ["入口活动编号"]}},
  "ends": [{{"name": 结论, "from": ["结束前的活动编号"], "condition": "可选条件"}}],
  "relations": [{{"from": "活动编号", "to": "活动编号", "type": "sequence|branch|parallel|join|rework|escalate|monitor|call",
                 "condition": "", "status": "fact", "sources": ["文件名#位置"]}}],
  "rules": [结论],
  "variants": [{{"condition": "适用条件", "requirement": 结论, "activities": ["活动编号"]}}],
  "conflicts": [{{"topic": "冲突主题", "alternatives": [结论, 结论], "adopted": "当前采用的说法"}}],
  "cases": [{{"name": "案例名", "origin": "source|derived", "path": ["START", "活动编号", "END"], "expected": 结论}}],
  "questions": [{{"topic": "主题", "question": "问题", "impact": "skeleton", "status": "missing|conflict|inference",
                 "sources": ["文件名#位置"], "current": "当前处理方式"}}]
}}
relations 只补充跨阶段的关系，以及阶段内部遗漏的关系，只连接顶层活动。
cases 的路径从 START 开始，到 END 结束（多个终点依次为 END、END2）。资料中有真实案例时 origin 写 source，否则推演 1 到 3 条并写 derived。
待确认问题最多 5 个，只保留影响流程骨架的问题。使用中文，只输出 JSON。
{CLAIM_GUIDE}"""

COVERAGE_SYSTEM = f"""你是一名业务流程审核员。请对照原始资料，检查当前流程是否遗漏了有业务意义的内容。
先找出资料中的业务事项（活动、步骤、判断、交接、规则、特例、交付件），再判断它们是否已经体现在流程中。
输出 JSON：
{{"checked": 检查的业务事项数量,
  "omissions": [{{"content": 结论, "stage": "应归属的阶段编号", "suggestion": "建议如何补充"}}]}}
只报告确实遗漏且影响业务理解的事项。忽略系统操作细节、文字错误和无关背景。使用中文，只输出 JSON。
{CLAIM_GUIDE}"""

REFINE_SYSTEM = f"""你是一名资深业务分析师。请回读原始资料，把指定活动拆细为子活动。
输出 JSON：
{{"summary": "用中文说明拆分思路和依据",
  "sub_mode": "sequence|parallel",
  "sub_activities": [{{"id": "父编号.1", "name": 结论, "kind": "task|decision", "role": "R1",
                      "description": 结论, "inputs": [结论], "outputs": [结论], "deliverables": [结论]}}],
  "relations": [{{"from": "子活动编号", "to": "子活动编号", "type": "sequence|branch|parallel|join|rework",
                 "condition": "", "status": "fact", "sources": ["文件名#位置"]}}]}}
优先依据原始资料。用户明确给出的内容标为 confirmed 并引用本次确认编号。
如果资料和用户都没有提供可拆分的依据，返回空的 sub_activities，并在 summary 中说明需要用户补充什么。
description、inputs、outputs、deliverables 与名称出处相同时可直接写字符串。使用中文，只输出 JSON。
{CLAIM_GUIDE}"""

INTENT_SYSTEM = """你是业务流程分析会话的助手。判断用户这句话想做什么，只输出 JSON：
{"action": "continue|cancel|exit|show|answer|understanding|skeleton|refine|rethink|edit|fill",
 "target": "相关的阶段或活动编号，可为空",
 "instruction": "整理后的用户要求"}
- continue：确认当前内容或拟改内容，继续
- cancel：放弃当前拟改内容
- exit：结束会话
- show：重新查看当前内容
- answer：用户在提问，想了解原因或依据，不要求修改
- understanding：修改对业务本质、对象、目的、边界、参与方的理解
- skeleton：合并、拆分、增删、重排或调整阶段，或调整角色和流程概述
- refine：把某个活动拆细为子活动，target 为活动编号
- rethink：重新理解并重新拆解某个阶段，target 为阶段编号
- edit：修改具体活动、关系、规则或回答待确认问题，target 尽量给出阶段编号
- fill：把遗漏检查发现的事项补进流程
"""

ANSWER_SYSTEM = """你是业务流程分析会话的助手。请根据当前分析结果和原始资料，用简洁的中文回答用户的问题，并说明依据。
不要修改任何内容。只输出 JSON：{"answer": "回答"}"""


def correction_system(base: str) -> str:
    return base + """

现在请根据用户的要求修正已有结果。回读原始资料，只修改用户要求涉及的内容，其余保持不变。
用户明确提供的业务内容标为 confirmed，并引用本次确认编号；来自资料的内容引用资料出处。
不要虚构业务事实。在输出 JSON 的顶层增加 "summary" 字段，用中文说明改了什么、依据是什么。"""
