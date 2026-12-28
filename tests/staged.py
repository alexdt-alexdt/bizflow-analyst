"""会话测试用的模拟模型回复。"""

import copy
import re

from sample import SAMPLE

from bizflow import prompts


def understanding(essence="保证采购需求真实合理并按需到货"):
    return {
        "summary": "各部门提出采购需求，经审批后由采购专员下单，仓库验收入库。", "src": "M1",
        "object": "采购需求", "essence": essence, "value": "控制采购成本", "boundary": "物资采购",
        "participants": ["申请人提出需求"], "decisions": ["是否批准采购"],
        "lifecycle": ["需求 → 订单 → 入库"], "terms": ["比价：比较多家报价"], "materials": ["管理办法规定流程"],
    }


def a(id, name, role, stage=None, **kw):
    return {"id": id, "name": name, "role": role, "stage": stage, "description": name + "的具体工作", **kw}


def r(f, t, type="sequence", condition=""):
    return {"from": f, "to": t, "type": type, "condition": condition}


def definition():
    proc = {k: v["text"] for k, v in SAMPLE["process"].items() if isinstance(v, dict)}
    proc.update(inputs=["采购需求"], outputs=["验收入库的物资"])
    stages = [{"id": s["id"], "name": s["name"]["text"], "goal": s["goal"]["text"],
               "exit_criteria": [x["text"] for x in s["exit_criteria"]], "src": "M1"} for s in SAMPLE["stages"]]
    stages[0]["deliverables"] = ["采购申请单"]
    return {
        "src": "M1", "process": proc,
        "roles": [{"id": x["id"], "name": x["name"], "responsibilities": [x["responsibilities"][0]["text"]]}
                  for x in SAMPLE["roles"]],
        "stages": stages,
        "activities": [
            a("010", "提交采购申请", "R2", "S1", deliverables=["采购申请单"]),
            a("020", "审批申请", "R1", "S1", kind="decision"),
            a("030", "采购准备", "R3", "S2", sub_activities=[a("030.1", "询价", "R3")]),
            a("040", "下达订单", "R3", "S2", deliverables=["采购订单"]),
            a("050", "到货验收", "R5", "S3"),
            a("060", "办理入库", "R5", "S3", deliverables=["入库单"]),
        ],
        "relations": [r("010", "020"), r("020", "010", "rework", "退回修改"), r("020", "030", "branch", "通过"),
                      r("030", "040"), r("040", "050"), r("050", "060")],
        "rules": ["所有采购须先申请后下单"],
        "cases": [{"name": "常规采购", "origin": "source", "path": ["START", "010", "END"], "expected": "物资入库"}],
        "questions": [SAMPLE["questions"][0]],
    }


TEMPLATE = {"name": "采购申请单", "kind": "表单", "format": "xlsx", "purpose": "记录采购需求", "activities": ["010"],
            "owner": "申请人", "receiver": "部门负责人",
            "sections": [{"title": "基本信息", "fields": [{"name": "申请人", "required": True},
                                                      {"name": "类别", "type": "选项", "options": ["常规", "紧急"]}]},
                         {"title": "明细", "columns": ["物资", "数量", "单价"]}]}


class Model:
    def __init__(self):
        self.calls = []
        self.intents = {}

    def __call__(self, body):
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        self.calls.append((system, user))
        if system == prompts.UNDERSTAND_SYSTEM:
            return {"understanding": understanding(),
                    "suggestions": [{"kind": "improve", "text": "小额采购可以简化审批", "reason": "审批耗时", "src": "M1"}]}
        if system == prompts.DISCUSS_SYSTEM:
            return {"reply": "明白，已更新理解。", "understanding": {"essence": "以合理成本及时获得合格物资"},
                    "suggestions": [{"id": "A01", "state": "accepted", "response": "同意"}]}
        if system == prompts.DEFINE_SYSTEM:
            return definition()
        if system == prompts.PATCH_SYSTEM:
            if "Q01" in user.split("用户要求", 1)[1].split("原始资料", 1)[0]:
                return {"summary": "已回答待确认问题", "remove": {"questions": ["Q01"]}}
            return {"summary": "已修改阶段", "activities": [{"id": "050", "description": "修改后的工作内容"}]}
        if system == prompts.REFINE_SYSTEM:
            aid = re.search(r'要拆细的活动：\n\{"id": "([^"]+)"', user).group(1)
            return {"summary": "依据原文拆成两步", "sub_mode": "sequence",
                    "sub_activities": [a(f"{aid}.1", "核对数量", "R5"), a(f"{aid}.2", "检查质量", "R5")],
                    "relations": [r(f"{aid}.1", f"{aid}.2")]}
        if system == prompts.SUBPROCESS_SYSTEM:
            sub = definition()
            sub["process"]["name"] = "采购准备子流程"
            sub["stages"] = sub["stages"][:1]
            sub["activities"] = [a("S10", "询价", "R3", "S1"), a("S20", "比价", "R3", "S1")]
            sub["relations"] = [r("S10", "S20")]
            sub["cases"] = []
            sub["summary"] = "拆出采购准备子流程"
            return sub
        if system == prompts.SUGGEST_SYSTEM:
            return {"suggestions": [{"kind": "gap", "text": "S3 缺少入库通知"}, {"kind": "improve", "text": "增加复核"}]}
        if system == prompts.TEMPLATE_SYSTEM:
            return {"templates": [copy.deepcopy(TEMPLATE)]}
        if system == prompts.TEMPLATE_PATCH_SYSTEM:
            sections = copy.deepcopy(TEMPLATE["sections"])
            sections[0]["fields"].append({"name": "预算"})
            return {"templates": [{"id": "T01", "sections": sections}], "summary": "增加预算字段"}
        if system == prompts.INTENT_SYSTEM:
            text = user.rsplit("用户回复：", 1)[1]
            return self.intents.get(text, {"action": "edit"})
        if system == prompts.ANSWER_SYSTEM:
            return {"answer": "因为管理办法第1页有规定。"}
        if system == prompts.FIX_SYSTEM:
            return {"summary": "无需修改"}
        raise AssertionError(system[:80])
