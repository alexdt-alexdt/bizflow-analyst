"""会话测试用的模拟模型回复。"""

import copy
import json
import re

from sample import FILE, SAMPLE, c

from bizflow import prompts


def understanding(essence="保证采购需求真实合理并按需到货"):
    return {
        "summary": "各部门提出采购需求，经审批后由采购专员下单，仓库验收入库。",
        "object": c("采购需求"), "essence": c(essence), "value": c("控制采购成本"), "boundary": c("物资采购"),
        "participants": [c("申请人提出需求")], "decisions": [c("是否批准采购")],
        "lifecycle": [c("需求 → 订单 → 入库")], "terms": [c("比价：比较多家报价")], "materials": [c("管理办法规定流程")],
    }


def a(id, name, role, stage=None, **kw):
    return {"id": id, "name": c(name), "role": role, "stage": stage, "description": name + "的具体工作", **kw}


def r(f, t, type="sequence", condition=""):
    return {"from": f, "to": t, "type": type, "condition": condition, "status": "fact", "sources": [f"{FILE}#第1页"]}


def definition():
    proc = copy.deepcopy(SAMPLE["process"])
    proc["overview"] = c("规范公司采购业务")
    proc["terms"] = [{"name": "比价", "definition": c("比较多家报价")}]
    stages = copy.deepcopy(SAMPLE["stages"])
    stages[0]["deliverables"] = ["采购申请单"]
    return {
        "process": proc, "roles": copy.deepcopy(SAMPLE["roles"]), "stages": stages,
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
        "start": {"name": c("采购需求"), "to": ["010"]},
        "ends": [{"name": c("结束"), "from": ["060"]}],
        "rules": [c("所有采购须先申请后下单")],
        "cases": [{"name": "常规采购", "origin": "source", "path": ["START", "010", "END"], "expected": c("物资入库")}],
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
                    "suggestions": [{"kind": "improve", "text": "小额采购可以简化审批", "reason": "审批耗时"}]}
        if system == prompts.DISCUSS_SYSTEM:
            return {"reply": "明白，已更新理解。", "understanding": understanding("以合理成本及时获得合格物资"),
                    "suggestions": [{"kind": "improve", "text": "小额采购可以简化审批", "state": "accepted",
                                     "response": "同意"}]}
        if system == prompts.DEFINE_SYSTEM:
            return definition()
        if system == prompts.STAGE_SYSTEM:
            part = json.loads(user.split("本阶段当前内容：\n", 1)[1].split("\n\n", 1)[0])
            part["activities"][0]["description"] = "修改后的工作内容"
            part["summary"] = "已修改阶段"
            return part
        if system == prompts.REFINE_SYSTEM:
            aid = re.search(r'要拆细的活动：\n\{"id": "([^"]+)"', user).group(1)
            return {"summary": "依据原文拆成两步", "sub_mode": "sequence",
                    "sub_activities": [a(f"{aid}.1", "核对数量", "R5"), a(f"{aid}.2", "检查质量", "R5")],
                    "relations": [r(f"{aid}.1", f"{aid}.2")]}
        if system.startswith(prompts.SUBPROCESS_SYSTEM):
            sub = definition()
            sub["process"]["name"] = c("采购准备子流程")
            sub["stages"] = sub["stages"][:1]
            sub["activities"] = [a("S10", "询价", "R3", "S1"), a("S20", "比价", "R3", "S1")]
            sub["relations"] = [r("S10", "S20")]
            sub["start"] = {"name": c("开始"), "to": ["S10"]}
            sub["ends"] = [{"name": c("结束"), "from": ["S20"]}]
            sub["cases"] = []
            sub["summary"] = "拆出采购准备子流程"
            return sub
        if system == prompts.SUGGEST_SYSTEM:
            return {"suggestions": [{"kind": "gap", "text": "S3 缺少入库通知"}, {"kind": "improve", "text": "增加复核"}]}
        if system.startswith(prompts.TEMPLATE_SYSTEM):
            t = copy.deepcopy(TEMPLATE)
            if "现在请根据用户的要求修正" in system:
                t["sections"][0]["fields"].append({"name": "预算"})
                return {"templates": [t], "summary": "增加预算字段"}
            return {"templates": [t]}
        if system == prompts.INTENT_SYSTEM:
            text = user.rsplit("用户回复：", 1)[1]
            return self.intents.get(text, {"action": "edit"})
        if system == prompts.ANSWER_SYSTEM:
            return {"answer": "因为管理办法第1页有规定。"}
        if system.startswith(prompts.REVISE_SYSTEM):
            d = json.loads(user.split("当前流程定义：\n", 1)[1].split("\n\n本次新增的人工确认：", 1)[0])
            d["questions"] = []
            d["summary"] = "已回答待确认问题"
            return d
        if system == prompts.REPAIR_SYSTEM:
            return json.loads(user.split("流程定义：\n", 1)[1])
        raise AssertionError(system[:80])
